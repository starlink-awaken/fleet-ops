"""probes.d/ts_health.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 重启后 Tailscale 没起来 —— 只在图形登录会话里跑的
Tailscale, 没人登录桌面它就不在; 而 unit-mac-03 用 standalone tailscaled(LaunchDaemon)所以没事。
⇒ 把"运行形态"变成可见指标, 让"重启后会失联"在重启之前就能看见。

口径(修复轮 1/5 按评审 I-1/I-2 收紧, 与计划文档同步):
  · ts_mode 的取值只描述【我们检测到了什么】, 不判定装的是哪个商店包:
      daemon = 存在名为 tailscaled 的进程(开源守护进程形态, 系统级常驻)
      app    = 存在 Tailscale 应用/扩展进程, 但没有 tailscaled 守护进程
      none   = 两者都没有
  · 读不到进程表(ps 不可用 / 执行失败)⇒ **整段不输出**(不拿 none/0 冒充"确实没在跑");
    面板据此显示"未采集", 而不是谎报一个值(仓规: 拿不到值就整行不输出)。
  · ts_gui_only = 1 当且仅当 ts_mode=app(只有应用形态、没有守护进程)。
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "ts_health.sh"

sys.path.insert(0, str(ROOT / "tools"))
sys.path.append(str(ROOT))          # collect.py 要 import hawkui.observation
import collect  # noqa: E402

from hawkui import domains, thresholds  # noqa: E402

THRESHOLDS = ROOT / "config" / "thresholds.toml"
METRICS = ROOT / "config" / "metrics.toml"

TS_KEYS = ("ts_running", "ts_mode", "ts_gui_only")
TS_MODES = {"daemon", "app", "none"}


class TsHealthProbeTests(unittest.TestCase):
    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_probe_reports_mode_and_gui_dependency(self):
        """形态与 GUI 依赖必须自洽: ts_gui_only=1 当且仅当 ts_mode=app。

        修复轮 1/5: 原来这条断言直接依赖环境里"一定有 ps、且断言 ts_mode 必然存在",
        在没有 ps 的机器上会 KeyError; 现在用假 ps(退出 0)造出确定形态 ⇒ 两平台都成立。
        """
        out = _run_probe_with_ps(["/usr/local/bin/tailscaled"])
        self.assertIn("ts_mode", out)
        self.assertIn(out["ts_mode"], TS_MODES)
        self.assertIn(out["ts_running"], {"0", "1"})
        self.assertIn(out["ts_gui_only"], {"0", "1"})
        self.assertEqual(out["ts_gui_only"], "1" if out["ts_mode"] == "app" else "0")

    def test_probe_output_is_all_or_nothing(self):
        """要么三键齐全且自洽, 要么一行都不出(读不到就整段不输出, 不许半截)。"""
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = {line.split("=", 1)[0]: line.split("=", 1)[1]
               for line in proc.stdout.splitlines() if "=" in line}
        if out:
            self.assertEqual(set(out), set(TS_KEYS))
            self.assertIn(out["ts_mode"], TS_MODES)
            self.assertEqual(out["ts_gui_only"], "1" if out["ts_mode"] == "app" else "0")


# ── 形态判据(用 PATH 影子造假 ps, 让各种形态各自能单独红) ─────────────

def _fake_ps(root, names, fail=False):
    """造假 ps: 输出若干进程名(带路径前缀 —— 顺带验证探针会剥掉路径前缀)。

    fail=True ⇒ 以非 0 退出(模拟"ps 不可用/被拦掉")。
    """
    bin_dir = pathlib.Path(root) / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / "ps"
    if fail:
        script.write_text("#!/bin/sh\nprintf 'ps: not usable\\n' >&2\nexit 127\n")
    else:
        quoted = " ".join(f"'{n}'" for n in names)
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' {quoted}\n")
    script.chmod(0o755)
    return bin_dir


def _run_probe_with_ps(names=None, ps_fails=False):
    """在假 ps 的 PATH 下跑探针, 返回 key=value 字典。"""
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = _fake_ps(tmp, names or [], fail=ps_fails)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                              env=env, timeout=20)
    assert proc.returncode == 0, proc.stderr
    return {line.split("=", 1)[0]: line.split("=", 1)[1]
            for line in proc.stdout.splitlines() if "=" in line}


class TsHealthModeTests(unittest.TestCase):
    """形态判据: 有 tailscaled ⇒ daemon; 只有应用/扩展进程 ⇒ app; 都没有 ⇒ none。"""

    def test_tailscaled_process_means_daemon(self):
        out = _run_probe_with_ps(["/usr/local/bin/tailscaled", "/sbin/launchd"])
        self.assertEqual(out["ts_mode"], "daemon")
        self.assertEqual(out["ts_running"], "1")
        self.assertEqual(out["ts_gui_only"], "0")

    def test_app_process_only_means_app(self):
        """Tailscale 应用进程(无守护进程)⇒ app 且 ts_gui_only=1。"""
        out = _run_probe_with_ps(["/Applications/Tailscale.app/Contents/MacOS/Tailscale"])
        self.assertEqual(out["ts_mode"], "app")
        self.assertEqual(out["ts_running"], "1")
        self.assertEqual(out["ts_gui_only"], "1")

    def test_network_extension_process_means_app(self):
        """macOS 的 network extension 进程(真机 unit-mac-01 实测)也算应用形态。"""
        out = _run_probe_with_ps(["io.tailscale.ipn.macsys.network-extension"])
        self.assertEqual(out["ts_mode"], "app")
        self.assertEqual(out["ts_gui_only"], "1")

    def test_no_tailscale_process_means_none(self):
        """ps 可用但确实没有 tailscale 进程 ⇒ 有效测量, 照常输出 none/0/0。"""
        out = _run_probe_with_ps(["/sbin/launchd", "/usr/bin/sshd"])
        self.assertEqual(out["ts_mode"], "none")
        self.assertEqual(out["ts_running"], "0")
        self.assertEqual(out["ts_gui_only"], "0")

    def test_daemon_wins_when_both_processes_present(self):
        out = _run_probe_with_ps(["/usr/local/bin/tailscaled",
                                  "/Applications/Tailscale.app/Contents/MacOS/Tailscale"])
        self.assertEqual(out["ts_mode"], "daemon")
        self.assertEqual(out["ts_gui_only"], "0")

    def test_process_names_are_matched_exactly(self):
        """近名进程不得被当成 daemon/app —— 判据必须是整行精确匹配。

        否则 `tailscaled-helper` 之类会命中 daemon 分支 ⇒ ts_gui_only=0 ⇒
        白名单机器上的告警被静默关掉(漏报方向)。
        """
        out = _run_probe_with_ps(["xtailscaled", "tailscaled-extra", "Tailscale Helper",
                                  "tailscaled.exe"])
        self.assertNotEqual(out["ts_mode"], "daemon")
        self.assertNotEqual(out["ts_mode"], "app")
        self.assertEqual(out["ts_mode"], "none")
        self.assertEqual(out["ts_gui_only"], "0")


class TsHealthUnreadableProbeTests(unittest.TestCase):
    """读不到进程表 ⇒ 整段不输出(不拿 0 冒充正常值)。"""

    def test_nothing_emitted_when_ps_unavailable(self):
        out = _run_probe_with_ps(ps_fails=True)
        self.assertEqual(out, {}, f"ps 不可用时必须整段不输出, 实际: {out}")

    def test_no_key_emitted_when_ps_unavailable(self):
        for key in TS_KEYS:
            with self.subTest(key=key):
                out = _run_probe_with_ps(ps_fails=True)
                self.assertNotIn(key, out)


# ── 封顶(2026-12-05 最终评审 C-1): ps 卡住不能拖死整段远端脚本 ──────────
#
# 背景: 探针片段按字母序拼进**同一段**远端 sh(整段只有 40s 共享预算)。被采集主机的
# 进程表可能卡住(内核进程表锁住、进程卡在不可中断睡眠)—— 一个卡死的片段会让整段
# 脚本永远不返回, 采集器只好把**整台机器**判成 down ⇒ 一台**活着**的机器被报成宕机,
# 连续两轮后按 reach=crit 告警。这正是本分支要消灭的误诊类别。

_HANGING_PS = "#!/bin/sh\nexec sleep 600 2>/dev/null\n"
# 探针自己的封顶是 5 秒 ⇒ 有界返回必须明显小于这个量级; 上限留足 CI 机器的余量。
_BOUNDED_S = 25.0


def _run_probe_with_hanging_ps():
    """PATH 影子造假一个永远挂住的 ps → (proc|None, 耗时秒)。

    ⚠ 影子脚本用 exec: 否则 sleep 会变成孤儿进程继续持有测试的输出管道, 测试自己挂住。
    """
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = pathlib.Path(tmp) / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "ps"
        script.write_text(_HANGING_PS)
        script.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        started = time.monotonic()
        try:
            proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                                  env=env, timeout=_BOUNDED_S)
        except subprocess.TimeoutExpired:
            return None, time.monotonic() - started
        return proc, time.monotonic() - started


class TsHealthHangingPsTests(unittest.TestCase):
    """ps 挂死 ⇒ 探针有界返回 + 整段不输出(不许拿 none/0 冒充"确实没在跑")。"""

    @classmethod
    def setUpClass(cls):
        cls.proc, cls.elapsed = _run_probe_with_hanging_ps()

    def test_probe_returns_within_bounded_time(self):
        self.assertIsNotNone(self.proc,
                             f"ps 挂住时探针没有在 {_BOUNDED_S}s 内返回 —— 封顶失效")
        self.assertLess(self.elapsed, _BOUNDED_S,
                        f"探针耗时 {self.elapsed:.1f}s, 超过有界上限")

    def test_probe_exit_code_is_zero(self):
        """探针是片段, 不能用退出语句 —— 挂死路径也必须正常收尾。"""
        self.assertIsNotNone(self.proc)
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)

    def test_nothing_emitted_when_ps_hangs(self):
        """超时不许输出 none/0/0 冒充"确实没在跑"。"""
        self.assertIsNotNone(self.proc)
        out = {line.split("=", 1)[0]: line.split("=", 1)[1]
               for line in self.proc.stdout.splitlines() if "=" in line}
        self.assertEqual(out, {}, f"ps 挂住时必须整段不输出, 实际: {out}")

    def test_no_ts_key_emitted_when_ps_hangs(self):
        for key in TS_KEYS:
            with self.subTest(key=key):
                self.assertIsNotNone(self.proc)
                self.assertNotIn(key, self.proc.stdout)

    def test_probe_writes_nothing_to_stderr(self):
        """封顶不能靠往 stderr 写噪音实现(sh 的作业通知会混进采集通道)。"""
        self.assertIsNotNone(self.proc)
        self.assertEqual(self.proc.stderr.strip(), "",
                         f"探针往 stderr 写了东西: {self.proc.stderr!r}")


# ── 指标注册(未在 metrics.toml 注册的键会被 parse_probe 静默丢弃) ────────

class TsHealthMetricWiring(unittest.TestCase):
    def test_metrics_registry_registers_ts_keys(self):
        raw = tomllib.loads(METRICS.read_text())["metrics"]
        self.assertEqual(raw["ts_running"]["type"], "int")
        self.assertEqual(raw["ts_mode"]["type"], "text")
        self.assertEqual(raw["ts_gui_only"]["type"], "int")
        for key in ("ts_running", "ts_mode", "ts_gui_only"):
            with self.subTest(key=key):
                self.assertFalse(raw[key]["history"])

    def test_parse_probe_keeps_registered_ts_keys(self):
        out = collect.parse_probe("ts_running=1\nts_mode=app\nts_gui_only=1\n")
        self.assertEqual(out["ts_running"], 1)
        self.assertEqual(out["ts_mode"], "app")
        self.assertEqual(out["ts_gui_only"], 1)

    def test_parse_probe_keeps_text_mode_none(self):
        """none 也是有效读数(机器上确实没有 tailscale 进程), 不能被当成"没测到"。"""
        out = collect.parse_probe("ts_running=0\nts_mode=none\nts_gui_only=0\n")
        self.assertEqual(out["ts_mode"], "none")
        self.assertEqual(out["ts_running"], 0)
        self.assertEqual(out["ts_gui_only"], 0)


# ── 阈值与采集器判定(只对点名的机器告警) ──────────────────────────────

class TsHealthThresholdContract(unittest.TestCase):
    def _thr(self):
        return tomllib.loads(THRESHOLDS.read_text())

    def test_group_has_warn_crit_and_host_allowlist(self):
        raw = self._thr()
        self.assertIn("ts_gui_only", raw)
        group = raw["ts_gui_only"]
        self.assertEqual(group["warn"], 0.5)
        self.assertEqual(group["crit"], 1.5)
        self.assertEqual(group["alert_hosts"], ["studio-01", "unit-mac-04"])

    def test_collector_alerts_allowlisted_host(self):
        out = collect.breaches({"ts_gui_only": 1}, self._thr(), "worker", "studio-01")
        self.assertIsNotNone(out.get("ts_gui"))
        self.assertEqual(out["ts_gui"][0], "warn")

    def test_collector_does_not_alert_other_hosts(self):
        """白名单之外的机器只在面板显示 —— 全队告警只会变成噪声。"""
        out = collect.breaches({"ts_gui_only": 1}, self._thr(), "worker", "unit-studio-01")
        self.assertNotIn("ts_gui", out)

    def test_collector_reports_normal_when_not_gui_only(self):
        out = collect.breaches({"ts_gui_only": 0}, self._thr(), "worker", "unit-mac-04")
        self.assertIn("ts_gui", out)
        self.assertIsNone(out["ts_gui"])

    def test_collector_ignores_missing_metric(self):
        """没测到(指标缺失)⇒ 不判定, 更不能当成"正常"以外的东西发告警。"""
        out = collect.breaches({"ts_running": 1}, self._thr(), "worker", "studio-01")
        self.assertNotIn("ts_gui", out)

    def test_alert_message_states_observation_not_product_form(self):
        """告警文案只陈述【我们观察到的事实】+ 处置建议, 不断言产品商店包形态。"""
        out = collect.breaches({"ts_gui_only": 1}, self._thr(), "worker", "studio-01")
        msg = out["ts_gui"][1]
        self.assertNotIn("App Store", msg)
        self.assertNotIn("appstore", msg)
        self.assertIn("tailscaled", msg)
        self.assertIn("B4", msg)


# ── 面板接线(采到了必须看得见) ──────────────────────────────────────

def _host(**kw):
    base = {"state": "up", "status": "up", "observed_at": 1000.0,
            "observation_age_s": 30.0, "fault_layer": "ok",
            "observation_source": {"collector": "unit-mac-01", "transport": "tailnet"}}
    base.update(kw)
    return base


class TsHealthPanelWiring(unittest.TestCase):
    def test_check_name_is_registered_in_check_to_metric(self):
        """不登记 ⇒ 面板"阈值命中"视图会跳过这条告警(A2 评审查出的真实缺口)。"""
        self.assertEqual(thresholds.CHECK_TO_METRIC.get("ts_gui"), "ts_gui_only")

    def test_threshold_group_has_chinese_label(self):
        self.assertIn("ts_gui_only", thresholds.GROUP_LABELS)

    def test_text_metric_is_in_always_metrics(self):
        """ts_mode 是文本型且无阈值组 ⇒ 不进这个集合就只是 state 里的死条目。"""
        self.assertIn("ts_mode", domains.COMPUTE_ALWAYS_METRICS)
        self.assertIn("ts_running", domains.COMPUTE_ALWAYS_METRICS)

    def test_compute_domain_shows_ts_metrics(self):
        rules = thresholds.flatten(thresholds.parse(THRESHOLDS.read_text()))
        d = domains.compute_domain(
            {"h": _host(ts_running=1, ts_mode="app", ts_gui_only=1)}, {}, rules, now=1000.0)
        metrics = d["objects"][0]["metrics"]
        self.assertIn("ts_mode", metrics)
        self.assertTrue(metrics["ts_mode"]["collected"])
        self.assertEqual(metrics["ts_mode"]["value"], "app")
        self.assertIn("ts_running", metrics)
        self.assertIn("ts_gui_only", metrics)
        self.assertEqual(metrics["ts_gui_only"]["status"], "warn")


if __name__ == "__main__":
    unittest.main()
