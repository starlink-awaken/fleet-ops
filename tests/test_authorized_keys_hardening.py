"""unit-mac-04 授权面收口的契约(2026-12-06 真机实测驱动的设计)。

背景(全部来自真机实测, 不是推测):
  ① unit-mac-04 的 ~/.ssh/authorized_keys 里只有第 3 行(`fleet-ops-M6` = 中枢那把机器钥匙)
     是**裸的** —— 无 from= 白名单、无强制命令 ⇒ 任何拿到这把私钥的机器都能在节点上拿全 shell。
  ② 本机 sshd 是 Apple 的 OpenSSH_10.5p1。矩阵实测(每案例一把一次性钥匙):
     `command="..."` 生效、`restrict` 生效(-tt 报 PTY allocation request failed),
     而 **`from="203.0.113.1"`(故意写错)仍然放行** ⇒ **本机不强制 from=**, 它是装饰性的。
     unit-mac-03 同款复现 ⇒ 是平台行为, 不是单机配置。
  ⇒ 所以收口只能靠 **restrict + command="<强制命令守卫>"**; from= 只能当纵深防御。

本测试锁住:
  A. 守卫 hosts/unit-mac-04/ssh/collector-guard.sh
     ① 白名单里的 8 种命令形状**逐字节**放行(形状来自 fleet-ops 采集器与 work-agent 巡检真实下发的命令);
     ② 白名单之外的命令一律拒绝(退出码 126)并记审计;
     ③ 采集器的探针协议(`sh -s --` + stdin)必须把 stdin 原样透传;
     ④ 每次调用(放行与拒绝都记)都留审计。
  B. 收口脚本 scripts/harden_unit_mac04_authorized_keys.sh
     ① 只改**指定 key-id** 那一行, 其它行逐字节不动(尤其人的 break-glass 那行);
     ② 幂等: 已合规再跑不备份、不改文件;
     ③ 备份可回滚; ④ 找不到 key-id 就不改; ⑤ 参数校验。
"""
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
HARDEN = REPO / "scripts" / "harden_unit_mac04_authorized_keys.sh"
GUARD = REPO / "hosts" / "unit-mac-04" / "ssh" / "collector-guard.sh"

# 发送方模块: 用来「当场抓它真实下发的命令形状」⇒ 白名单不许与发送方各写各的。
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))
from hawkui.direct import REMOTE_PROBE_CMD  # noqa: E402
import service_inventory  # noqa: E402

# 采集器(collect.py)、面板直读(hawkui/direct.py)与巡检(fleet_connectivity_check.py)
# 真实下发的命令形状 —— 逐字节。
# ⚠ 这份清单**只用于和守卫脚本里的白名单比对**, 守卫脚本才是真源
#   (GUARD_SHAPES 从脚本里解析出来)⇒ 两边不许各写各的。
ALLOWED_SHAPES = [
    "sh -s --",
    "sh -s -- v6",
    "sh -s -- egress",
    "sh -s -- v6 egress",
    "/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock serve status 2>&1 | head -3",
    'curl -s --noproxy "*" -m 4 -o /dev/null -w "%{http_code}" '
    "http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models",
    "/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock status --json",
    "printf ok",
    "echo ok",
    "/usr/libexec/sftp-server",
    'HC=$(grep -c "disable_background_health_check: true" '
    "/Volumes/Model/omlx/gateway/litellm-config.yaml); "
    "LP=$(test -s /Volumes/Model/omlx/bin/omlx_loadplan.py && echo 1 || echo 0); "
    'SW=$(ls /System/Volumes/VM/ 2>/dev/null | grep -c "^swapfile"); '
    'echo "hc=$HC loadplan=$LP swapfiles=$SW"',
    "mkdir -p ~/Project/fleet-ops/tools 2>/dev/null; "
    "if [ ! -f ~/Project/fleet-ops/tools/discover_services.py ]; then "
    "mkdir -p ~/Project/fleet-ops/tools; fi; "
    "cd ~/Project/fleet-ops 2>/dev/null || exit 9; "
    "if [ ! -f tools/discover_services.py ]; then echo MISSING_SCRIPT; exit 9; fi; "
    "P=$(command -v python3.13 || command -v python3) && $P tools/discover_services.py --json",
    # 服务发现的第二种形状(采集器改成「scp 到 /tmp 再跑」时用):
    # ⚠ 两条并存是有意的 —— 采集器用哪条都通 ⇒ 中途换实现不会把通道打成静默 down。
    "P=$(command -v python3.13 || command -v python3) || exit 9; "
    "$P /tmp/fleet-discover.py --json 2>&1",
]


def guard_shapes() -> set:
    """从守卫脚本里**解析**出白名单形状 —— 脚本是真源, 测试不许另抄一份。"""
    shapes = set()
    in_case = False
    for line in GUARD.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith('case "$CMD" in'):
            in_case = True
            continue
        if not in_case:
            continue
        if stripped.startswith("*)"):
            break
        if stripped.startswith("'"):
            shapes.add(stripped.split("'", 2)[1])
    return shapes


DENIED_SHAPES = [
    "echo PWNED_MARKER",
    "rm -rf /tmp/x",
    "curl -s http://evil.example.com",
    "sh -c 'curl http://evil.example.com'",
    "sh -s",              # 少一个 -- ⇒ 不是白名单形状
    "sh -s -- v6 egress extra",
    "",                   # 空命令
    "printf ok; rm -rf /",
]

# 真机 authorized_keys 的形状。公钥必须是**真的**(收口脚本会逐行用 ssh-keygen -l 校验
# 每个公钥可解析 ⇒ 假钥匙会被正确地拒掉), 但只是本机临时生成的一次性钥匙。
def _gen_key(directory: pathlib.Path, name: str) -> str:
    """生成一次性 ed25519 钥匙, 返回 "ssh-ed25519 <base64> <comment>"。"""
    path = directory / name
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(path)],
        check=True, capture_output=True, timeout=30,
    )
    return (path.parent / (path.name + ".pub")).read_text(encoding="utf-8").strip()


def _ak_fixture(directory: pathlib.Path) -> str:
    personal = _gen_key(directory, "xiamingxing725@gmail.com")
    machine = _gen_key(directory, "fleet-ops-M6")
    studio = _gen_key(directory, "work-agent-m4-studio-omlx-v1")
    auto = _gen_key(directory, "omlx-localhost-autostart")
    gateway = _gen_key(directory, "omlx-localhost-gateway")
    resident = _gen_key(directory, "omlx-localhost-resident")
    return (
        personal + "\n"
        "\n"
        + machine + "\n"
        + 'from="100.93.88.38,192.168.77.203",restrict,'
          'command="/usr/bin/python3.11 -I -B /x/studio-readiness.py" ' + studio + "\n"
        + 'command="~/.local/share/omlx/run-autostart.sh",from="127.0.0.1,::1",restrict ' + auto + "\n"
        + 'command="~/.local/share/omlx/run-gateway.sh",from="127.0.0.1,::1",restrict ' + gateway + "\n"
        + 'command="~/.local/share/omlx/run-resident.sh",from="127.0.0.1,::1",restrict ' + resident + "\n"
    )


ALLOW_FROM = "100.93.88.38,192.168.77.203"


class CollectorGuardTests(unittest.TestCase):
    """守卫脚本本身: 白名单放行 / 其余拒绝 / stdin 透传 / 审计。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="guard-test-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.log = self.home / ".local" / "state" / "fleet-ops" / "ssh-guard.log"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, cmd: str, stdin: str = "") -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["SSH_ORIGINAL_COMMAND"] = cmd
        env["HOME"] = str(self.home)
        env["SSH_CONNECTION"] = "100.93.88.38 55555 192.168.77.204 22"
        return subprocess.run(
            ["sh", str(GUARD)], input=stdin, capture_output=True, text=True,
            env=env, timeout=30,
        )

    def _audit(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def test_guard_source_exists_and_is_posix_sh(self):
        self.assertTrue(GUARD.exists(), "守卫脚本必须在仓内(它是真源)")
        first = GUARD.read_text(encoding="utf-8").splitlines()[0]
        self.assertTrue(first.startswith("#!"), "守卫脚本要有 shebang")
        self.assertIn("sh", first)

    def test_whitelist_shapes_are_allowed(self):
        for shape in ALLOWED_SHAPES:
            with self.subTest(shape=shape):
                proc = self._run(shape)
                self.assertNotIn("拒绝未授权", proc.stderr,
                                 "白名单形状不该被拒: %r" % shape)
                self.assertIn("result=allow", self._audit())

    def test_test_list_and_guard_script_agree(self):
        """守卫脚本是白名单的真源 ⇒ 测试里那份清单必须与它逐条一致(不许各写各的)。"""
        self.assertEqual(sorted(guard_shapes()), sorted(ALLOWED_SHAPES),
                         "守卫脚本的白名单与测试清单不一致 ⇒ 两边有一份是旧的")

    def test_panel_direct_probe_shape_is_whitelisted(self):
        """面板直读(hawkui/direct.py)下发的形状必须在白名单里。

        ⚠ 2026-12-11 实测: 它原来发的是裸 `sh -s` ⇒ 被守卫拒(unit-mac-04 的 ssh-guard.log
          累计 694 次 deny)⇒ 面板对 04 的直读静默失效(拿不到就整条没有, 面板不报错)。
          ⇒ 这里锁住发送方用的形状, 防止它再漂回契约外。
        """
        shape = " ".join(REMOTE_PROBE_CMD)
        self.assertIn(shape, guard_shapes(),
                      "面板直读的形状 %r 不在守卫白名单里 ⇒ 该通道会静默变瞎" % shape)

    def test_service_discovery_shape_is_whitelisted(self):
        """服务发现的远端命令必须在白名单里 —— **当场抓发送方实际发的命令**来比对。

        为什么当场抓: 那条命令是一长串内联字符串(解释器查找 + 路径判定)⇒ 人手抄会漂
        ⇒ 抓发送方真实下发的字节才是唯一可靠的口径。
        ⚠ 发送方改了形状 ⇒ 这条测试红 ⇒ 必须同改 hosts/unit-mac-04/ssh/collector-guard.sh
          (否则那条通道会被守卫静默拒掉, 而面板不报错)。
        """
        captured = []

        def fake_ssh_run(node, remote, *args, **kwargs):
            captured.append(remote)
            return (0, "", "")

        original = service_inventory.ssh_run
        service_inventory.ssh_run = fake_ssh_run
        try:
            service_inventory.discover_on("unit-mac-04")
        finally:
            service_inventory.ssh_run = original
        self.assertEqual(1, len(captured), "应当正好抓到一条远端命令")
        self.assertIn(captured[0], guard_shapes(),
                      "服务发现实际下发的形状不在守卫白名单里 ⇒ 该通道会被静默拒绝: %r"
                      % captured[0])

    def test_non_whitelist_commands_are_denied(self):
        for shape in DENIED_SHAPES:
            with self.subTest(shape=shape):
                proc = self._run(shape)
                self.assertEqual(126, proc.returncode,
                                 "越权命令必须以 126 退出: %r" % shape)
                self.assertIn("拒绝未授权", proc.stderr)
                self.assertIn("result=deny", self._audit())

    def test_probe_stdin_is_passed_through(self):
        proc = self._run("sh -s --", stdin="echo probe_marker_ok\n")
        self.assertIn("probe_marker_ok", proc.stdout,
                      "采集器探针的 stdin 必须原样透传给远端 sh")
        self.assertEqual(0, proc.returncode)

    def test_audit_records_both_outcomes_with_source_ip(self):
        self._run("printf ok")
        self._run("echo nope")
        audit = self._audit()
        self.assertIn("result=allow", audit)
        self.assertIn("result=deny", audit)
        self.assertIn("src=100.93.88.38", audit)

    def test_deny_does_not_leak_the_requested_output(self):
        proc = self._run("echo PWNED_MARKER")
        self.assertNotIn("PWNED_MARKER", proc.stdout)
        self.assertNotIn("PWNED_MARKER", proc.stderr)

    def test_learn_mode_allows_but_records_unknown(self):
        """learn 模式: 未知形状放行(不打断通道)但记账 ⇒ 用来摸真实命令集。"""
        mode_file = self.home / ".local" / "state" / "fleet-ops" / "collector-guard.mode"
        mode_file.parent.mkdir(parents=True, exist_ok=True)
        mode_file.write_text("learn\n", encoding="utf-8")
        proc = self._run("echo LEARNED_MARKER")
        self.assertNotEqual(126, proc.returncode, "learn 模式不该拒绝")
        self.assertIn("LEARNED_MARKER", proc.stdout)
        self.assertIn("result=learn", self._audit())

    def test_learn_mode_does_not_relax_the_whitelist_semantics(self):
        """learn 模式下白名单形状仍走 allow(不落 learn)。"""
        mode_file = self.home / ".local" / "state" / "fleet-ops" / "collector-guard.mode"
        mode_file.parent.mkdir(parents=True, exist_ok=True)
        mode_file.write_text("learn\n", encoding="utf-8")
        self._run("printf ok")
        self.assertIn("result=allow", self._audit())
        self.assertNotIn("result=learn", self._audit())

    def test_missing_mode_file_means_enforce(self):
        proc = self._run("echo PWNED_MARKER")
        self.assertEqual(126, proc.returncode, "没有模式文件时必须按 enforce 走")


class HardenAuthorizedKeysTests(unittest.TestCase):
    """收口脚本: 只改一行 / 幂等 / 可回滚 / 找不到就不改 / 参数校验。"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="harden-test-"))
        self.keys = self.tmp / "keys"
        self.keys.mkdir()
        self.ak = self.tmp / "authorized_keys"
        self.before = _ak_fixture(self.keys)
        self.ak.write_text(self.before, encoding="utf-8")
        self.guard = self.tmp / "collector-guard.sh"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(HARDEN), *args], capture_output=True, text=True, timeout=90
        )

    def _apply(self) -> subprocess.CompletedProcess:
        return self._run("--apply", "--key-id", "fleet-ops-M6",
                         "--allow-from", ALLOW_FROM, "--file", str(self.ak),
                         "--guard-file", str(self.guard))

    def _lines(self) -> list[str]:
        return self.ak.read_text(encoding="utf-8").splitlines()

    def _target(self) -> str:
        for line in self._lines():
            if line.endswith("fleet-ops-M6"):
                return line
        self.fail("找不到目标行")

    def test_apply_rewrites_only_the_target_line(self):
        proc = self._apply()
        self.assertEqual(0, proc.returncode, proc.stderr)
        target = self._target()
        self.assertIn("restrict", target)
        self.assertIn('command="%s"' % self.guard, target)
        self.assertIn('from="%s"' % ALLOW_FROM, target)
        self.assertIn("fleet-ops-M6", target)
        # 其它行逐字节不动
        before_lines = self.before.splitlines()
        after_lines = self._lines()
        self.assertEqual(len(before_lines), len(after_lines))
        for old, new in zip(before_lines, after_lines):
            if old.endswith("fleet-ops-M6"):
                continue
            self.assertEqual(old, new, "非目标行被改了: %r -> %r" % (old, new))

    def test_apply_installs_guard_with_0755(self):
        self.assertEqual(0, self._apply().returncode)
        self.assertTrue(self.guard.exists(), "守卫脚本应被下发")
        mode = stat.S_IMODE(self.guard.stat().st_mode)
        self.assertEqual(0o755, mode, "守卫脚本权限应为 0755, 实际 %o" % mode)

    def test_apply_is_idempotent(self):
        self.assertEqual(0, self._apply().returncode)
        after_first = self.ak.read_text(encoding="utf-8")
        backups_first = sorted(p.name for p in self.tmp.glob("authorized_keys.bak-*"))
        proc = self._apply()
        self.assertEqual(0, proc.returncode)
        self.assertEqual(after_first, self.ak.read_text(encoding="utf-8"),
                         "已合规再跑不得改文件")
        backups_second = sorted(p.name for p in self.tmp.glob("authorized_keys.bak-*"))
        self.assertEqual(backups_first, backups_second,
                         "已合规再跑不得产生新备份")

    def test_check_reports_drift_then_clean(self):
        drift = self._run("--check", "--key-id", "fleet-ops-M6",
                          "--allow-from", ALLOW_FROM, "--file", str(self.ak),
                          "--guard-file", str(self.guard))
        self.assertEqual(1, drift.returncode, "未加固时应报漂移")
        self.assertEqual(self.before, self.ak.read_text(encoding="utf-8"),
                         "--check 不得写文件")
        self.assertEqual(0, self._apply().returncode)
        clean = self._run("--check", "--key-id", "fleet-ops-M6",
                           "--allow-from", ALLOW_FROM, "--file", str(self.ak),
                           "--guard-file", str(self.guard))
        self.assertEqual(0, clean.returncode, "加固后应无漂移")

    def test_rollback_restores_original(self):
        self.assertEqual(0, self._apply().returncode)
        self.assertNotEqual(self.before, self.ak.read_text(encoding="utf-8"))
        back = self._run("--rollback", "--key-id", "fleet-ops-M6",
                         "--allow-from", ALLOW_FROM, "--file", str(self.ak),
                         "--guard-file", str(self.guard))
        self.assertEqual(0, back.returncode, back.stderr)
        self.assertEqual(self.before, self.ak.read_text(encoding="utf-8"),
                         "回滚必须还原原文")

    def test_unknown_key_id_changes_nothing(self):
        proc = self._run("--apply", "--key-id", "no-such-key",
                          "--allow-from", ALLOW_FROM, "--file", str(self.ak),
                          "--guard-file", str(self.guard))
        self.assertNotEqual(0, proc.returncode, "找不到 key-id 必须非 0 退出")
        self.assertEqual(self.before, self.ak.read_text(encoding="utf-8"),
                         "找不到 key-id 时一个字节都不许改")

    def test_argument_validation(self):
        cases = [
            ("--check", "--file", str(self.ak)),                       # 缺 --key-id/--allow-from
            ("--check", "--key-id", "fleet-ops-M6", "--file", str(self.ak)),   # 缺 --allow-from
            ("--check", "--allow-from", ALLOW_FROM, "--file", str(self.ak)),  # 缺 --key-id
            ("--check", "--apply", "--key-id", "fleet-ops-M6",
             "--allow-from", ALLOW_FROM, "--file", str(self.ak)),       # 模式互斥
            ("--check", "--key-id", "fleet-ops-M6", "--allow-from", ALLOW_FROM),
        ]
        for args in cases:
            with self.subTest(args=args):
                proc = self._run(*args)
                self.assertEqual(2, proc.returncode, "参数校验应退出 2: %r" % (args,))
        bad = self._run("--check", "--key-id", "fleet-ops-M6",
                        "--allow-from", "not-an-ip", "--file", str(self.ak),
                        "--guard-file", str(self.guard))
        self.assertEqual(2, bad.returncode, "--allow-from 格式非法应退出 2")


if __name__ == "__main__":
    unittest.main()
