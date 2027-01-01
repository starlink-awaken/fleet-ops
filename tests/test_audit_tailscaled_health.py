import contextlib
import io
import re
import shutil
import subprocess
import sys
import types
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
AUDIT = REPO / "tools" / "audit-tailscaled-health.sh"
FIX04 = REPO / "tools" / "fix-unit-mac-04-controlplane.sh"


def _extract_dns_snippet(body: str) -> str:
    """取出审计脚本里 DNS 判定那段内嵌 python（**跑的就是仓内那份**）。"""
    idx = body.index("DNS->controlplane")
    start = body.index("python3 -c '", idx) + len("python3 -c '")
    end = body.index("' 2>/dev/null", start)
    return body[start:end]


def _run_dns_snippet(snippet: str, v4_addrs, v6_addrs=()) -> str:
    """用假 socket 跑那段 python（不联网、不读机器状态）。"""
    fake = types.ModuleType("socket")
    fake.AF_INET = 2
    fake.AF_INET6 = 10

    def _getaddrinfo(host, port, *args, **kwargs):
        out = [(2, 1, 6, "", (a, port)) for a in v4_addrs]
        out += [(10, 1, 6, "", (a, port, 0, 0)) for a in v6_addrs]
        return out

    fake.getaddrinfo = _getaddrinfo
    buf = io.StringIO()
    with mock.patch.dict(sys.modules, {"socket": fake}):
        with contextlib.redirect_stdout(buf):
            exec(snippet, {})  # noqa: S102 —— 跑的就是仓内脚本里的那段判定
    return buf.getvalue().strip()


class ControlplaneJudgementTests(unittest.TestCase):
    """tailscaled 控制面体检脚本的判据必须对（2026-12-11 订正）。

    背景：旧版审计脚本把 DNS 解析到的 192.200.0.x 判成「假地址/错误段」⇒ **假阳性**。
    Tailscale 控制面**就在** 192.200.0.0/16（仓内台账 §0.17/§0.19 实证：
    controlplane 实连 peer = 192.200.0.104；getent/dig @8.8.8.8 给 192.200.0.107/113/114，
    当时被判「正确 A 记录 ⇒ DNS 未被污染」）。

    真隐患是 **IPv6 拨不通**：unit-mac-04 的 tailscaled 日志是
    `dial tcp [2606:b740:49::107]:443: connect: operation timed out`
    ⇒ DNS 正常、A 记录正常，是 IPv6 路径不可达 ⇒ tailscaled 优先拨 v6 ⇒ 被登出。

    ⇒ 下面第一条是**行为**断言（跑仓内那段判定），其余是口径/只读断言。
    """

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()
        cls.snippet = _extract_dns_snippet(cls.body)

    def test_audit_script_exists_and_is_valid_bash(self):
        """仓内惯例：tools/ 下用显式解释器调用的脚本（bash tools/xxx.sh）统一 644，
        带可执行位的是被 cron/launchd 当命令跑的那批（cycle.sh / sync-*.sh / watchdog*.sh）
        ⇒⇒ 这里只锁「存在 + 语法正确」，不拿可执行位当契约。"""
        self.assertTrue(AUDIT.is_file(), f"{AUDIT} 不在仓库里")
        if shutil.which("bash") is None:
            self.skipTest("本机没有 bash")
        proc = subprocess.run(["bash", "-n", str(AUDIT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")

    def test_controlplane_range_is_not_flagged_as_abnormal(self):
        """控制面权威段内的地址 ⇒ 必须判 OK（这条锁的是行为，不是字符串）。"""
        out = _run_dns_snippet(self.snippet, ["192.200.0.103", "192.200.0.105"])
        self.assertTrue(out.startswith("OK"), f"控制面地址被误判为异常: {out}")
        self.assertIn("192.200.0.103", out)

    def test_address_outside_controlplane_range_is_flagged(self):
        """段外地址才值得看一眼 ⇒ 判据不许被改成「一律 OK」。"""
        out = _run_dns_snippet(self.snippet, ["10.11.12.13"])
        self.assertTrue(out.startswith("⚠"), f"段外地址没被标出来: {out}")
        self.assertIn("10.11.12.13", out)

    def test_dns_snippet_reports_v4_and_v6(self):
        out = _run_dns_snippet(self.snippet, ["192.200.0.103"], ["2606:b740:49::101"])
        self.assertIn("v4=", out)
        self.assertIn("v6=", out)
        self.assertIn("2606:b740:49::101", out)

    def test_audit_script_must_not_ship_fake_label(self):
        self.assertNotIn("fake", self.body,
                         "控制面地址不是假地址，不许再贴这个标签")
        self.assertIn("192.200.0.0/16", self.body,
                      "必须写明控制面权威段，让读脚本的人知道依据")

    def test_audit_script_measures_v4_and_v6_separately(self):
        self.assertIn("curl -4", self.body, "必须单独实测 v4 控制面")
        self.assertIn("curl -6", self.body,
                      "必须单独实测 v6 控制面（unit-mac-04 同类隐患的真判据）")

    def test_audit_script_stays_read_only(self):
        """体检脚本只读：命令位置不许出现写动作（行首命令匹配，避开 tcp/grep 之类误伤）。"""
        forbidden = [
            r"(?m)^\s*rm\s", r"(?m)^\s*mv\s", r"(?m)^\s*cp\s", r"(?m)^\s*tee\s",
            r"(?m)^\s*systemctl\s", r"launchctl\s+(bootstrap|bootout|kickstart|load|unload)\b",
            r"defaults\s+write", r"(?m)^\s*>",
        ]
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, self.body),
                                  f"体检脚本必须只读，命中 {pattern}")

    def test_fix_script_no_longer_blames_dns(self):
        body = FIX04.read_text()
        self.assertNotIn("192.200.0.x（错误地址）", body,
                         "DNS 解析到 192.200.0.x 是正确的，不许说成错误地址")
        self.assertIn("192.200.0.0/16", body, "必须写明控制面权威段")
        self.assertIn("IPv6", body, "真因是 IPv6 路径不可达，必须写明")


class FleetFallbackTests(unittest.TestCase):
    """T0 横向审计必须把可验证的旁路纳入探测路径。"""

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()

    def test_mac04_uses_lan_fallback_through_hv01(self):
        self.assertIn('unit-mac-04)', self.body)
        self.assertIn('xiamingxing@192.168.77.204', self.body)
        self.assertIn('direct LAN', self.body)
        self.assertIn('collector-guard', self.body)
        self.assertIn("'sh -s --'", self.body)
        self.assertIn("exec /bin/bash -s -- --local", self.body)

    def test_exec_host_keeps_lan_fallback(self):
        self.assertIn('unit-hv-02)', self.body)
        self.assertIn('root@192.168.77.10', self.body)

    def test_mac04_transport_failure_is_unknown(self):
        # 两条路径都不可达且命中传输类特征 ⇒ UNKNOWN(2), 不冒充 FAILED
        self.assertIn('UNKNOWN (Tailscale SSH 与 LAN fallback 均不可达，未判定服务健康)', self.body)
        self.assertIn('grep -Eqi "$TRANSPORT_ERROR_RE"', self.body)
        self.assertIn("TRANSPORT_ERROR_RE='operation timed out|connection timed out|timed out|", self.body)
        self.assertIn("permission denied|authentication|banner exchange|unknown port", self.body)

    def test_nas_is_verified_at_interface_level(self):
        # NAS 的 Tailscale 在容器内, SSH 账号无 Docker socket 权限 ⇒ 只能验接口层。
        # ⚠ 口径: 接口 UP + 期望 IP 就算 OK; 直连不通再走 -J unit-hv-01; 两路都不通才 UNKNOWN。
        self.assertIn('audit result: OK (interface-level; container exec unavailable without Docker socket access)', self.body)
        self.assertIn('xiamingxing@192.168.77.235', self.body)
        self.assertIn('-J unit-hv-01', self.body)
        self.assertIn('audit result: UNKNOWN (NAS direct LAN SSH failed)', self.body)

    def test_unit_ops02_falls_back_to_hv01_pct_exec_with_exact_rc(self):
        import os
        import tempfile

        self.assertIn("unit-ops-02)", self.body)
        self.assertIn("root@192.168.77.33", self.body)
        self.assertIn("pct exec 100 -- bash -s -- --local", self.body)
        block = self.body[self.body.index("TRANSPORT_ERROR_RE="):self.body.index('if [ "${1:-}" = "--fleet" ]')]
        for fake_rc, expected_rc, expect_text in [
            (0, 0, "audit result: OK (LXC 100 tailscaled verified via PVE hv-01 pct exec)"),
            (1, 1, "audit result: FAILED (LXC 100 tailscaled"),
            (2, 2, "audit result: UNKNOWN"),
        ]:
            with self.subTest(fake_rc=fake_rc), tempfile.TemporaryDirectory() as td:
                fake_ssh = Path(td) / "ssh"
                cap_file = Path(td) / "stdin.cap"
                fake_ssh.write_text(
                    "#!/usr/bin/env bash\n"
                    'for a in "$@"; do case "$a" in *pct*exec*) cat > "' + str(cap_file) + '"; '
                    "echo '  Online            : True'; "
                    "echo '  local audit rc    : 0'; exit " + str(fake_rc) + ";; esac; done\n"
                    "echo 'Permission denied (publickey,password)' >&2\n"
                    "exit 255\n"
                )
                fake_ssh.chmod(0o755)
                dummy_script = Path(td) / "audit.sh"
                dummy_script.write_text("# dummy\n")
                script = "SCRIPT_PATH=" + str(dummy_script) + "\n" + block + "\nrun_remote_audit unit-ops-02\n"
                r = subprocess.run(
                    ["/bin/bash", "-c", script],
                    env={**os.environ, "PATH": td + ":" + os.environ.get("PATH", "")},
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(r.returncode, expected_rc, msg=r.stdout + r.stderr)
                self.assertIn(expect_text, r.stdout)
                if fake_rc == 0:
                    self.assertEqual(cap_file.read_text(), "# dummy\n", "stdin 探针脚本必须完整送达远端")


class RosterDerivationTests(unittest.TestCase):
    """2026-12-22 (§0.89): 名单不再手写 —— 手写 7 个 unit-* 别名与 inventory 的
    tier=T0/T1 口径对不上（control-01/infra-ops-01 是 T0 却没覆盖，unit-hv-02 /
    unit-hv-03 / unit-net-01 根本不是 inventory id）。名单必须从 inventory 派生,
    否则新增 T0 机器漏登记不会在审计里表现为"少一台"。
    """

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()

    def test_roster_is_derived_from_inventory(self):
        self.assertIn('FLEETOPS_TAILSCALE_T0_NODES:-', self.body)
        self.assertIn('inventory', self.body)
        self.assertIn('"hosts.toml"', self.body)
        self.assertIn('ssh_alias', self.body)
        self.assertIn('("T0", "T1")', self.body)

    def test_derivation_picks_a_python_with_tomllib(self):
        # 中枢上 `python3` 是系统 3.9(无 tomllib) ⇒ 必须显式挑 3.11+ 的解释器,
        # 否则派生失败会静默退化成单节点(unit-mac-03), 整份审计只覆盖一台。
        self.assertIn("import tomllib", self.body)
        self.assertIn("/opt/homebrew/bin/python3.13", self.body)
        self.assertIn("PY", self.body)

    def test_fallback_roster_is_single_node(self):
        # 派生失败时的兜底必须是明确的单节点, 不能悄悄变成空名单(那会"零覆盖即零告警")
        self.assertIn("printf 'unit-mac-03'", self.body)

    def test_derivation_survives_std_in_and_no_file(self):
        # 派生脚本从 stdin 执行 ⇒ 不能用 __file__ 定位仓库根, 否则必然失败
        self.assertNotIn("pathlib.Path(__file__).resolve().parent.parent", self.body)
        self.assertIn("FLEETOPS_ROOT", self.body)


class ProbeHangTimeoutTests(unittest.TestCase):
    """远端脚本/tailscale CLI 卡死时审计自身必须封顶截断，且超时归 UNKNOWN 不冒充 FAILED。"""

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()

    def test_run_capped_kills_hung_command_and_preserves_fast_command(self):
        import time
        block = self.body[self.body.index("run_capped() {"):self.body.index("run_remote_audit() {")]
        t0 = time.monotonic()
        r1 = subprocess.run(["/bin/bash", "-c", block + "\nrun_capped 1 sleep 30\n"],
                            capture_output=True, text=True, timeout=10)
        d1 = time.monotonic() - t0
        self.assertEqual(r1.returncode, 124, msg=r1.stderr)
        self.assertIn("Operation timed out", r1.stderr)
        self.assertLess(d1, 5.0, f"卡死命令应在约1s被截断，实测 {d1:.2f}s")

        t1 = time.monotonic()
        r2 = subprocess.run(["/bin/bash", "-c", block + "\nrun_capped 5 printf 'OK123\\n'\n"],
                            capture_output=True, text=True, timeout=5)
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(r2.stdout, "OK123\n")
        self.assertLess(time.monotonic() - t1, 2.0)

    def test_sigterm_trapped_exit_255_still_counts_as_timeout(self):
        """OpenSSH 客户端收到 SIGTERM 会捕获并以 255 退出（非 143）——必须仍识别为超时 124。"""
        block = self.body[self.body.index("run_capped() {"):self.body.index("run_remote_audit() {")]
        py_prog = "import signal,sys,time; signal.signal(signal.SIGTERM, lambda s,f: sys.exit(255)); time.sleep(30)"
        import shlex
        cmd = block + "\nrun_capped 1 python3 -c " + shlex.quote(py_prog) + "\n"
        r = subprocess.run(["/bin/bash", "-c", cmd], capture_output=True, text=True, timeout=8)
        self.assertEqual(r.returncode, 124, msg=r.stderr)
        self.assertIn("Operation timed out", r.stderr)

    def test_stdin_script_delivered_and_empty_rc0_rejected(self):
        import os
        import tempfile
        block = self.body[self.body.index("TRANSPORT_ERROR_RE="):self.body.index('if [ "${1:-}" = "--fleet" ]')]
        with tempfile.TemporaryDirectory() as td:
            cap = Path(td) / "cap.txt"
            fake_ssh = Path(td) / "ssh"
            fake_ssh.write_text(
                "#!/usr/bin/env bash\n"
                f'cat > "{cap}"\n'
                'if [ "${EMPTY_MODE:-0}" = "1" ]; then exit 0; fi\n'
                "echo '  BackendState      : Running'\n"
                "echo '  Online            : True'\n"
                "echo '  local audit rc    : 0'\n"
                "exit 0\n"
            )
            fake_ssh.chmod(0o755)
            dummy = Path(td) / "script.sh"
            dummy.write_text("# UNIQUE_PROBE_PAYLOAD_98765\n")
            base = f'SCRIPT_PATH="{dummy}"\nFLEETOPS_TAILSCALE_NODE_TIMEOUT=5\n' + block

            r1 = subprocess.run(["/bin/bash", "-c", base + "\nrun_remote_audit unlisted-test-node\n"],
                               capture_output=True, text=True, timeout=10,
                               env={**os.environ, "PATH": td + ":" + os.environ.get("PATH", "")})
            self.assertEqual(r1.returncode, 0, msg=r1.stdout + r1.stderr)
            self.assertEqual(cap.read_text(), "# UNIQUE_PROBE_PAYLOAD_98765\n", "后台封装不得把 stdin 改成 /dev/null")

            r2 = subprocess.run(["/bin/bash", "-c", base + "\nrun_remote_audit unlisted-test-node\n"],
                               capture_output=True, text=True, timeout=10,
                               env={**os.environ, "PATH": td + ":" + os.environ.get("PATH", ""), "EMPTY_MODE": "1"})
            self.assertEqual(r2.returncode, 2, msg=r2.stdout + r2.stderr)
            self.assertIn("拒绝假绿", r2.stdout)

    def test_hung_ssh_maps_to_unknown_rc2_quickly(self):
        import os
        import tempfile
        import time
        block = self.body[self.body.index("TRANSPORT_ERROR_RE="):self.body.index('if [ "${1:-}" = "--fleet" ]')]
        self.assertNotIn("command ssh -o BatchMode=yes", self.body, "所有远端 SSH 调用都必须经 run_capped 封顶")
        with tempfile.TemporaryDirectory() as td:
            fake_ssh = Path(td) / "ssh"
            # 模拟真实 OpenSSH：收到 SIGTERM 后捕获并以 255 退出
            fake_ssh.write_text(
                "#!/bin/sh\nexec python3 -c 'import signal,time,sys; "
                "signal.signal(signal.SIGTERM, lambda s,f: sys.exit(255)); time.sleep(30)'\n"
            )
            fake_ssh.chmod(0o755)
            dummy = Path(td) / "script.sh"
            dummy.write_text("# dummy\n")
            script = (
                f'SCRIPT_PATH="{dummy}"\nFLEETOPS_TAILSCALE_NODE_TIMEOUT=1\n'
                + block + "\nrun_remote_audit unlisted-test-node\n"
            )
            t0 = time.monotonic()
            r = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=15,
                              env={**os.environ, "PATH": td + ":" + os.environ.get("PATH", "")})
            dt = time.monotonic() - t0
        self.assertEqual(r.returncode, 2, msg=r.stdout + r.stderr)
        self.assertIn("audit result: UNKNOWN", r.stdout)
        self.assertLess(dt, 8.0, f"卡死 SSH 应在节点预算(1s)附近结束，实测 {dt:.2f}s")


if __name__ == "__main__":
    unittest.main()


class T0RosterCoverageTests(unittest.TestCase):
    """2026-12-22 §0.91: 名单派生必须覆盖全部 T0。

    上一版只认 ssh_alias, 把 genesis-obs-01(access_name=unit-ops-02) 与
    infra-net-01(access_name=unit-net-01) 两台 T0 漏掉了 —— 它们从未被审计。
    """

    SCRIPT = REPO / "tools" / "audit-tailscaled-health.sh"

    @classmethod
    def setUpClass(cls):
        cls.body = cls.SCRIPT.read_text()

    def test_derivation_considers_access_name(self):
        self.assertIn("h.get(\"access_name\")", self.body)

    def test_derivation_falls_back_to_tailnet_ip_for_t0(self):
        self.assertIn("h.get(\"tailnet_ip\") or h[\"id\"]", self.body)

    def test_derivation_keeps_t0_even_without_any_entry(self):
        self.assertIn("if h.get(\"tier\") != \"T0\":", self.body)

    def test_derivation_tries_alias_access_name_id_aliases(self):
        self.assertIn(
            'candidates = [h.get("ssh_alias"), h.get("access_name"), h["id"], *h.get("aliases", [])]',
            self.body,
        )

    def test_roster_actually_covers_all_active_t0(self):
        """真跑派生：inventory 里每个 active T0 都必须出现在名单里。"""
        import os

        py = shutil.which("python3.13") or sys.executable
        env = {**os.environ, "FLEETOPS_ROOT": str(REPO)}
        snippet = self.body.split("<<'PYEOF'", 1)[1].split("\nPYEOF", 1)[0].split("\n", 1)[1]
        out = subprocess.run(
            [py, "-c", snippet], capture_output=True, text=True, env=env, timeout=60
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        roster = out.stdout.split()

        import tomllib

        data = tomllib.loads((REPO / "inventory" / "hosts.toml").read_text())
        t0 = [h for h in data["host"] if h.get("tier") == "T0" and h.get("status") == "active"]
        self.assertGreaterEqual(len(t0), 5, "inventory 的 T0 数量异常，先查清单")
        for h in t0:
            expected = h.get("ssh_alias") or h.get("access_name") or h["id"]
            self.assertIn(
                expected, roster, f"T0 {h['id']} 未被审计名单覆盖(名单={roster})"
            )


class AuditObservationBlindnessTests(unittest.TestCase):
    """§0.91: 全部 UNKNOWN 不能让审计 exit 0 —— 那是观测面失效。"""

    SCRIPT = REPO / "tools" / "audit-tailscaled-health.sh"

    def test_fleet_mode_counts_unknown(self):
        body = self.SCRIPT.read_text()
        self.assertIn("unknown=$((unknown + 1))", body)
        self.assertIn('echo "tailscale_t0_audit: 观测面失效', body)

    def test_majority_unknown_forces_nonzero_exit(self):
        body = self.SCRIPT.read_text()
        self.assertIn('[ "$unknown" -gt $((total / 2)) ]', body)


class AuditDegradedVsDownTests(unittest.TestCase):
    """§0.91: Online=True 但 Health 非空(单条 DERP 中继故障)是「降级」, 不是宕机。

    事故依据(2026-12-22 hub 实测): 285h-03 / studio-ts / unit-studio 三台 Health 均为
    "could not connect to the 'Alibaba-Beijing' relay server", 但 Online=True —— 节点在
    tailnet 里活着, 只是某个 DERP 区域不通。此前 health_count != 0 一律判 FAILED, 把降级
    和宕机混为一谈 ⇒ 告警噪声。判据收敛: 只有 BackendState != Running 或 Online != True 才 rc=1。
    """

    SCRIPT = REPO / "tools" / "audit-tailscaled-health.sh"

    def test_health_count_no_longer_forces_failed(self):
        body = self.SCRIPT.read_text()
        # 判死(rc=1)那条 elif 只允许看 backend/online, 不许再带 health_count。
        self.assertIn('elif [ "$backend" != "Running" ] || [ "$online" != "True" ]; then', body)
        self.assertNotIn('[ "$online" != "True" ] || [ "$health_count" -ne 0 ]; then', body)

    def test_degraded_prints_warning_not_failed(self):
        body = self.SCRIPT.read_text()
        self.assertIn("降级告警", body)
        # 降级分支必须排在判死分支之后(先判死, 再判降级), 且只 printf 不置 local_rc。
        self.assertIn('elif [ "$health_count" -ne 0 ]; then', body)
        block = body.split('elif [ "$backend" != "Running" ]', 1)[1].split('printf "  local audit rc', 1)[0]
        self.assertIn("降级告警", block)


class AuditTransientRecheckTests(unittest.TestCase):
    """§0.90 遗留 / §0.91: 掉线自愈窗口 2–8 分钟, 首次 Online=False 常是瞬态。

    中枢每 300s 跑一次审计, 恰落在自愈窗口里就会把"正在自愈的节点"报成 FAILED ⇒
    假告警。修复: --fleet 汇总里只对命中瞬态签名(`BackendState=Running` 且
    `Online=False`)的节点补一次延时复测, 自愈则记 TRANSIENT 不判死; 真宕机
    (BackendState != Running)与传输类(rc=2)不复核。
    """

    SCRIPT = REPO / "tools" / "audit-tailscaled-health.sh"

    def test_fleet_rechecks_transient_signature(self):
        body = self.SCRIPT.read_text()
        self.assertIn("BackendState      : Running", body)
        self.assertIn("Online            : False", body)
        self.assertIn("FLEETOPS_TAILSCALE_RECHECK_SLEEP", body)

    def test_transient_recovered_is_not_counted_as_failed(self):
        body = self.SCRIPT.read_text()
        # 复测自愈 ⇒ TRANSIENT + continue, 不进 rc=1。
        self.assertIn("audit result: TRANSIENT", body)
        block = body.split("rc2=$?", 1)[1].split("echo \"[$node] audit result: FAILED", 1)[0]
        self.assertIn("TRANSIENT", block)
        self.assertIn("continue", block)

    def test_rc2_unknown_still_counts_as_observation_blindness(self):
        # 复测传输失败不能算健康, 仍进 unknown 计数。
        body = self.SCRIPT.read_text()
        self.assertIn('[ "$rc2" -eq 2 ]', body)
