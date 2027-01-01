"""ts_proxy_watchdog 单元测试(v2): 隧道退避重启策略 + 端到端代理探测 + curl 取值口径。

背景 (2026-12-08 实测事故):
    13:00-14:40 三条 SOCKS5 隧道全灭, 四台单位实验网 mac 同时掉出 tailnet。
    触发源是我们自己的隧道重启风暴: base unit 原本 Restart=always + RestartSec=1 +
    StartLimitIntervalSec=0 => 每秒一次 root SSH 登录尝试, 持续数小时 =>
    腾讯云「云镜主机安全」判定暴力破解并封禁我们的出口 IP(两次 ttl:7260)。

    旧版 watchdog 的策略是「探测失败即 systemctl restart 隧道 unit」, 这个动作本身就是
    制造 SSH 登录的机器, 会加重上面的封禁; v2 把它改成「三个条件同时满足才重启」:
        (a) unit 当前 active; (b) 已 active 满 120 秒; (c) 连续失败 >= 3 次;
    外加同一 unit 两次主动重启之间至少间隔 300 秒。

    10:22-10:29 那一轮是另一个故障面: 代理进程活着、日志完全静默, 逐条探测 SOCKS 上行
    发现不了, 只有经代理自身发一次真实 CONNECT 请求才能发现 => 端到端探测保留, 且代理
    的失败计数必须与隧道计数分开。
"""
import datetime
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WATCHDOG = Path(__file__).resolve().parent.parent / "tools" / "ts_proxy_watchdog.sh"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

STATE_DIR_LITERAL = 'STATE_DIR="/run/ts-proxy-watchdog"'

# 假 systemctl: 只实现 watchdog 用到的子命令, 调用全部记进 ${FAKE_LOG}
FAKE_SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "${FAKE_LOG}"
unit_arg=""
for a in "$@"; do
  case "$a" in
    *.service|*.timer) unit_arg="$a" ;;
  esac
done
case "$1" in
  is-active)
    for u in ${FAKE_INACTIVE_UNITS:-}; do
      if [ "$unit_arg" = "$u" ]; then exit 3; fi
    done
    exit 0
    ;;
  list-unit-files)
    # ⚠ 复现**真机**行为: 模板实例(wg-quick@xxx.service)不在 list-unit-files 里列出
    #   —— 实测真机 `systemctl list-unit-files "wg-quick@wg-tsproxy.service" --no-legend`
    #   返回空且 exit 1。⇒ 若 watchdog 拿 list-unit-files 判「装没装」, 会把模板实例
    #   误判成「没装」⇒ 整段 WG 检测被静默跳过(这个坑只有真机干跑才暴露)。
    case "$unit_arg" in
      *@*.service) exit 0 ;;
    esac
    echo "${unit_arg} enabled"
    exit 0
    ;;
  show)
    for a in "$@"; do
      case "$a" in
        --property=ActiveEnterTimestamp)
          printf 'ActiveEnterTimestamp=%s\\n' "${FAKE_ACTIVE_TS:-}"
          ;;
        --property=LoadState)
          printf 'LoadState=%s\\n' "${FAKE_LOAD_STATE:-loaded}"
          ;;
      esac
    done
    exit 0
    ;;
  restart)
    echo "RESTART ${unit_arg}" >> "${FAKE_LOG}"
    exit 0
    ;;
esac
exit 0
"""

# 假 curl: 按端口返回 http_code; 退出码可模拟 curl 失败
FAKE_CURL = """#!/bin/bash
is_proxy=0
port=""
prev=""
for a in "$@"; do
  case "$prev" in
    --socks5-hostname) port="${a##*:}" ;;
  esac
  case "$a" in
    --proxy) is_proxy=1 ;;
  esac
  prev="$a"
done
if [ "$is_proxy" = "1" ]; then
  printf '%s' "${FAKE_PROXY_CODE:-302}"
  exit "${FAKE_PROXY_RC:-0}"
fi
# v4: 站点出口探针(URL 含 IP 字面量 223.5.5.5) —— 默认健康,
#     测试用 FAKE_EGRESS_CODE=000 模拟「站点无出口」。
for a in "$@"; do
  case "$a" in
    *223.5.5.5*) printf '%s' "${FAKE_EGRESS_CODE:-200}"; exit "${FAKE_EGRESS_RC:-0}" ;;
  esac
done
code="${FAKE_SOCKS_CODE:-000}"
rc="${FAKE_SOCKS_RC:-0}"
old_ifs="$IFS"
IFS=','
for pair in ${FAKE_SOCKS_CODES:-}; do
  p="${pair%%=*}"
  c="${pair#*=}"
  if [ "$p" = "$port" ]; then code="$c"; fi
done
# v4: 按端口指定 curl 退出码 —— 7=CURLE_COULDNT_CONNECT(端口未监听),
#     97=代理握手失败(端口在听), 28=超时。
for pair in ${FAKE_SOCKS_RCS:-}; do
  p="${pair%%=*}"
  c="${pair#*=}"
  if [ "$p" = "$port" ]; then rc="$c"; fi
done
IFS="$old_ifs"
printf '%s' "$code"
exit "$rc"
"""

# 假 date: 补上 GNU 的 `-d "<YYYY-MM-DD HH:MM:SS>" +%s`(watchdog 用它换算 active 时长)
# ⚠ FAKE_NOW 允许测试注入"当前时间"(epoch 秒) —— WG 停滞判定的观测窗口(>=180s)
#   需要跨轮推进才能被确定性地驱动。`-d` 分支不受影响(它只用于换算 systemd 时间戳)。
FAKE_DATE = """#!/bin/bash
if [ "${1:-}" = "-d" ]; then
  ts="$2"
  if /bin/date -j -f "%Y-%m-%d %H:%M:%S" "$ts" "+%s" >/dev/null 2>&1; then
    exec /bin/date -j -f "%Y-%m-%d %H:%M:%S" "$ts" "+%s"
  fi
  exec /bin/date -d "$ts" "+%s"
fi
if [ "${1:-}" = "+%s" ] && [ -n "${FAKE_NOW:-}" ]; then
  printf '%s\\n' "$FAKE_NOW"
  exit 0
fi
exec /bin/date "$@"
"""

# 假 wg: 由环境变量驱动
#   FAKE_WG_FAIL=1     -> wg 命令失败(模拟 wg 缺失 / 接口不存在)
#   FAKE_WG_NO_PEER=1  -> dump 只有接口行(没有 peer)
#   FAKE_WG_PEER_LINE  -> dump 的 peer 行
# ⚠ peer 行格式: <pubkey> <preshared> <endpoint> <allowed-ips> <latest-handshake> <rx> <tx> <keepalive>
#   watchdog 取 $5=handshake(epoch 秒) $6=rx(接收字节) $7=tx(发送字节)
FAKE_WG = """#!/bin/bash
if [ "${FAKE_WG_FAIL:-0}" = "1" ]; then exit 1; fi
if [ "${1:-}" != "show" ]; then exit 0; fi
if [ "${3:-}" != "dump" ]; then exit 0; fi
# 接口行: <private-key> <listen-port> <fwmark>
printf 'cHJpdmF0ZWtleT0xMjM0NTY3ODkwMTIzNDU2Nzg5MA== 47602 0\\n'
if [ "${FAKE_WG_NO_PEER:-0}" = "1" ]; then exit 0; fi
printf '%s\\n' "${FAKE_WG_PEER_LINE:-PEERKEY=none 10.200.77.1 10.200.77.1/32 0 0 0 15}"
"""

# 假 logger: watchdog 每条日志都会调 logger。macOS 的 logger 走系统日志, 机器负载高时
# 会阻塞, 把测试拖成超时; 这里换成空实现, 让测试不依赖宿主机 syslog。
FAKE_LOGGER = """#!/bin/bash
exit 0
"""


def _read_watchdog() -> str:
    return WATCHDOG.read_text(encoding="utf-8")


def _local_ts(offset_seconds: int) -> str:
    """本机 localtime 风格的 systemd 时间戳(脚本按 localtime 解析)。"""
    moment = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=offset_seconds)
    return moment.strftime("%a %Y-%m-%d %H:%M:%S %Z")


class WatchdogSourceContractTests(unittest.TestCase):
    """静态结构断言: 保证端到端探测与自愈逻辑不会被静默删除。"""

    def setUp(self):
        self.src = _read_watchdog()

    def test_watchdog_file_exists_and_is_bash(self):
        self.assertTrue(WATCHDOG.exists(), "tools/ts_proxy_watchdog.sh 必须存在")
        self.assertTrue(self.src.startswith("#!/usr/bin/env bash"))

    def test_has_end_to_end_probe_through_proxy_itself(self):
        """必须经代理自身(--proxy)发真实请求, 而非只测 SOCKS 上行。"""
        self.assertIn("--proxy", self.src, "watchdog 必须含 --proxy 端到端探测")
        self.assertRegex(
            self.src,
            r"--proxy\s+\"?\$\{?PROXY_PROBE_URL",
            "端到端探测必须走 PROXY_PROBE_URL 指向的代理入口",
        )

    def test_end_to_end_probe_targets_controlplane(self):
        """端到端探测的目标必须是控制面域名(与 PROBE_URL 同源)。"""
        self.assertRegex(self.src, r'PROBE_URL="https://controlplane\.tailscale\.com/"')

    def test_proxy_probe_uses_separate_failure_state_file(self):
        """代理的失败计数必须与各隧道分开, 否则互相干扰。"""
        self.assertIn("PROXY_FAIL_FILE", self.src)
        self.assertRegex(self.src, r'PROXY_FAIL_FILE="\$\{STATE_DIR\}/[^"]*proxy[^"]*"')

    def test_end_to_end_failure_triggers_proxy_restart(self):
        """连续失败达阈值必须重启代理进程(这是本次事故缺失的自愈动作)。"""
        self.assertIn("HEAL restarting ts-controlplane-proxy.service", self.src)
        self.assertIn("systemctl restart ts-controlplane-proxy.service", self.src)

    def test_health_codes_cover_redirects(self):
        """健康判定必须接受 3xx 重定向(控制面根路径实测返回 302)。"""
        for code in ("200", "301", "302", "307", "308"):
            self.assertIn(f'"{code}"', self.src, f"健康码 {code} 必须在判定集合内")

    def test_failure_counter_is_not_reset_on_first_failure(self):
        """首次失败只累加计数, 不得立刻重启(与隧道探测保持同样的防抖口径)。"""
        block = self.src.split("PROXY_FAIL_FILE", 1)[-1]
        self.assertIn("consecutive_failures", block)
        self.assertIn("curr=$((prev + 1))", block)
        self.assertIn("curr >= FAIL_THRESHOLD", block)

    def test_curl_failure_yields_exactly_000_not_concatenated_code(self):
        """curl 失败时 -w 已输出 '000', 再 || echo 000 会得到 '000000'。

        旧写法 `|| echo 000` 与 `-w '%{http_code}'` 叠加会产生 '000000';
        本测试锁定规范写法: 用 `|| code=000` 覆盖而非追加。
        """
        self.assertNotRegex(
            self.src,
            r"-w\s+'%\{http_code\}'[^\n]*\|\|\s*echo\s+000",
            "curl 失败处理不得用 `|| echo 000`(会与 -w 输出叠加成 000000)",
        )
        self.assertRegex(
            self.src,
            r"\|\|\s*(\{\s*curl_rc=\$\?;\s*)?code=000",
            "SOCKS 探测失败必须用 code=000 覆盖(不能追加), 并保留 curl 退出码",
        )
        self.assertRegex(self.src, r"\|\|\s*proxy_code=000", "端到端探测失败应写成 || proxy_code=000")

    def test_script_passes_strict_mode(self):
        self.assertIn("set -euo pipefail", self.src)

    def test_tunnel_thresholds_are_constants(self):
        """v2 的三条门槛必须常量化, 便于现场按机器调整。"""
        self.assertRegex(self.src, r"(?m)^TUNNEL_FAIL_THRESHOLD=3$", "TUNNEL_FAIL_THRESHOLD 必须是 3")
        self.assertRegex(self.src, r"(?m)^TUNNEL_MIN_ACTIVE_SEC=120$", "TUNNEL_MIN_ACTIVE_SEC 必须是 120")
        self.assertRegex(
            self.src,
            r"(?m)^TUNNEL_MIN_RESTART_INTERVAL=300$",
            "TUNNEL_MIN_RESTART_INTERVAL 必须是 300",
        )

    def test_tunnel_restart_is_gated_by_all_three_conditions(self):
        """隧道重启必须同时受 active / active 时长 / 连续失败次数 三道闸门约束。"""
        self.assertIn("unit_is_active", self.src, "必须先判断 unit 当前是否 active")
        self.assertIn("unit_active_seconds", self.src, "必须取 unit 的 active 时长")
        self.assertRegex(self.src, r"age\s*<\s*TUNNEL_MIN_ACTIVE_SEC")
        self.assertRegex(self.src, r"curr\s*<\s*TUNNEL_FAIL_THRESHOLD")
        self.assertRegex(self.src, r"delta\s*<\s*TUNNEL_MIN_RESTART_INTERVAL")

    def test_inactive_unit_is_never_restarted(self):
        """unit 非 active 时必须交回 systemd 的 Restart=always, 不叠加重启。"""
        self.assertIn("交回 systemd 自己的 Restart=always", self.src)
        self.assertRegex(self.src, r"if\s+!\s*unit_is_active\s+\"\$unit\"")

    def test_skip_reason_is_logged_as_warn(self):
        """不满足条件时必须打 WARN 说明为什么没重启, 而不是静默跳过。"""
        self.assertIn("WARN skip restart", self.src)

    def test_never_kills_foreign_processes(self):
        """守护脚本不得 pkill / kill 任何不是自己启动的进程(注释里提到不算)。"""
        code = "\n".join(
            line for line in self.src.splitlines() if not line.lstrip().startswith("#")
        )
        for pattern in (r"\bpkill\b", r"\bkillall\b", r"\bkill\s+-9\b"):
            self.assertNotRegex(code, pattern, f"watchdog 不得使用 {pattern}")


class _FakeWatchdogEnv(unittest.TestCase):
    """假环境基类: 假 systemctl/curl/date/logger/wg, 以及运行脚本的辅助方法。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir(parents=True, exist_ok=True)
        self.state = self.root / "state"
        self.log = self.root / "calls.log"
        for name, body in (
            ("systemctl", FAKE_SYSTEMCTL),
            ("curl", FAKE_CURL),
            ("date", FAKE_DATE),
            ("logger", FAKE_LOGGER),
            ("wg", FAKE_WG),
        ):
            path = self.fake_bin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

    def _run(self, **env_extra: str) -> str:
        env = dict(os.environ)
        env["PATH"] = f"{self.fake_bin}:{env['PATH']}"
        env["FAKE_LOG"] = str(self.log)
        env.update(env_extra)
        src = _read_watchdog().replace(STATE_DIR_LITERAL, f'STATE_DIR="{self.state}"')
        script = self.root / "watchdog_under_test.sh"
        script.write_text(src, encoding="utf-8")
        script.chmod(0o755)
        # ⚠ stdin=subprocess.DEVNULL: 与仓内 §0.53 已加固写法一致 —— 子进程继承父进程
        #   stdin 是本仓 §0.53 记录过的整轮挂死成因(脚本某条路径去读 stdin ⇒ 永久阻塞)。
        result = _run_guard.run(
            ["bash", str(script)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def _calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def _restart_count(self, unit: str) -> int:
        return sum(1 for line in self._calls().splitlines() if line.strip() == f"RESTART {unit}")


class WatchdogBehaviorTests(_FakeWatchdogEnv):
    """行为级断言: 用假 systemctl/curl/date 驱动脚本, 验证自愈真的发生。"""

    def _failing_sv(self, **extra: str) -> dict:
        """只让 17891(ts-proxy-tunnel-sv.service)那条 SOCKS 探测失败。"""
        env = {
            "FAKE_SOCKS_CODES": "17891=000,17892=200,17893=200",
            "FAKE_PROXY_CODE": "302",
        }
        env.update(extra)
        return env

    def test_inactive_tunnel_unit_is_not_restarted(self):
        """unit 非 active ⇒ watchdog 不重启它(交回 systemd 自己的 Restart=always)。"""
        env = self._failing_sv(
            FAKE_INACTIVE_UNITS="ts-proxy-tunnel-sv.service",
            FAKE_ACTIVE_TS=_local_ts(-600),
        )
        out = ""
        for _ in range(4):
            out = self._run(**env)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            0,
            "unit 非 active 时不得重启隧道",
        )
        self.assertIn("skip restart ts-proxy-tunnel-sv.service", out)
        self.assertIn("不是 active", out)

    def test_tunnel_under_min_active_age_is_not_restarted(self):
        """unit 刚起来不到 120 秒 ⇒ 不重启(还在启动窗口, 可能尚未 bind 出 SOCKS 端口)。"""
        env = self._failing_sv(FAKE_ACTIVE_TS=_local_ts(-60))
        out = ""
        for _ in range(4):
            out = self._run(**env)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            0,
            "active 时长不足 120 秒时不得重启隧道",
        )
        self.assertIn("启动窗口", out)

    def test_tunnel_restart_needs_three_consecutive_failures(self):
        """连续失败 < 3 次不重启; 攒够 3 次且其余条件满足才重启。"""
        env = self._failing_sv(FAKE_ACTIVE_TS=_local_ts(-600))
        out1 = self._run(**env)
        self.assertEqual(self._restart_count("ts-proxy-tunnel-sv.service"), 0)
        self.assertIn("consecutive_failures=1/3", out1)
        out2 = self._run(**env)
        self.assertEqual(self._restart_count("ts-proxy-tunnel-sv.service"), 0)
        self.assertIn("consecutive_failures=2/3", out2)
        out3 = self._run(**env)
        self.assertIn("consecutive_failures=3/3", out3)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            1,
            "连续失败 3 次且 active/active 时长都满足时必须重启隧道",
        )

    def test_second_tunnel_restart_is_blocked_by_cooldown(self):
        """同一 unit 两次主动重启间隔 < 300 秒 ⇒ 第二次不再重启。"""
        env = self._failing_sv(FAKE_ACTIVE_TS=_local_ts(-600))
        for _ in range(3):
            self._run(**env)
        self.assertEqual(self._restart_count("ts-proxy-tunnel-sv.service"), 1)
        out = ""
        for _ in range(3):
            out = self._run(**env)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            1,
            "冷却期内不得再次重启同一 unit",
        )
        self.assertIn("冷却期", out)

    def test_proxy_e2e_failure_restarts_proxy_and_keeps_counters_independent(self):
        """端到端探测连续失败达阈值 ⇒ 重启代理; 代理计数与隧道计数互不干扰。"""
        env = self._failing_sv(
            FAKE_SOCKS_CODES="17891=200,17892=200,17893=200",
            FAKE_PROXY_CODE="000",
        )
        out1 = self._run(**env)
        self.assertEqual(self._restart_count("ts-controlplane-proxy.service"), 0)
        self.assertIn("WARN ts-controlplane-proxy.service", out1)
        state_files = sorted(
            p.name
            for p in self.state.iterdir()
            # wg-session.observation 是 v3 新增的 WG 会话观测快照(不是失败计数),
            # 隧道全健康时它也会被写入, 故不参与"失败计数文件"的比对。
            if not p.name.startswith("wg-session.observation")
        )
        self.assertEqual(
            state_files,
            ["ts-controlplane-proxy.service.fails"],
            "隧道全健康时不得产生任何隧道的失败计数文件",
        )
        out2 = self._run(**env)
        self.assertIn("HEAL restarting ts-controlplane-proxy.service", out2)
        self.assertEqual(self._restart_count("ts-controlplane-proxy.service"), 1)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            0,
            "代理探测失败不得牵连隧道重启",
        )

    def test_curl_failure_reports_code_000_not_concatenated_code(self):
        """curl 失败时 code 必须是 000, 不是被拼出来的 000000。"""
        env = self._failing_sv(FAKE_SOCKS_CODES="17891=000", FAKE_SOCKS_RC="7")
        out = self._run(**env)
        self.assertIn("(socks5:17891 HTTP 000)", out)
        self.assertNotIn("000000", out)

    def test_health_codes_pass_and_clear_failure_counter(self):
        """健康码判定为通过, 并把失败计数清零。"""
        fail_file = self.state / "ts-proxy-tunnel-sv.service.fails"
        for code in ("200", "301", "302", "307", "308"):
            with self.subTest(code=code):
                # 先造一次失败(计数=1)
                self._run(**self._failing_sv(FAKE_SOCKS_CODES="17891=000,17892=200,17893=200"))
                self.assertTrue(fail_file.exists())
                # 再换成健康码: 判定通过 + 计数清零 + 报 RECOVERED
                out = self._run(
                    **self._failing_sv(FAKE_SOCKS_CODES=f"17891={code},17892=200,17893=200")
                )
                self.assertNotIn("WARN ts-proxy-tunnel-sv.service", out, f"健康码 {code} 必须判定为通过")
                self.assertIn("RECOVERED ts-proxy-tunnel-sv.service", out)
                self.assertFalse(
                    fail_file.exists(),
                    f"健康码 {code} 之后失败计数必须被清零",
                )

    def test_never_uses_batch_unload_or_wildcard_restart(self):
        """守护脚本不得做批量停服类动作(只允许重启自己管的那几个 unit)。"""
        src = _read_watchdog()
        restarts = re.findall(r"systemctl restart \"?([^\s\"']+)", src)
        for target in restarts:
            self.assertIn(
                target,
                {
                    "ts-controlplane-proxy.service",
                    "$unit",
                    "wg-quick@wg-tsproxy.service",
                },
                f"出现未预期的重启目标: {target}",
            )


WG_PEER_TEMPLATE = (
    # ⚠ 字段数必须与真实 `wg show <iface> dump` 的 peer 行一致(8 个):
    #   <pubkey> <preshared-key> <endpoint> <allowed-ips> <latest-handshake> <rx> <tx> <keepalive>
    #   watchdog 取 $5=handshake(epoch 秒) $6=rx(接收字节) $7=tx(发送字节)。
    #   少写一个字段会让 $5/$6 整体错位(曾导致健康会话被误判成停滞)。
    "PUBKEY=abc123def456 PRESHARED=none 10.200.77.1 10.200.77.1/32 {hs} {rx} {tx} 15"
)


class WatchdogWireGuardStallTests(_FakeWatchdogEnv):
    """WireGuard 会话停滞检测(v3)。

    背景 (2026-12-08 16:0x 实测):
        wg-quick@wg-tsproxy 是 **oneshot 型 unit**, 稳态 ActiveState=active + SubState=exited
        ⇒ v2 里 `systemctl is-active --quiet wg-quick@wg-tsproxy.service ||
           systemctl restart ...` 的重启分支**从不执行**(一个从未生效的守卫)。
        而 WG 会话真停住时, SSH over WG 建不起来(实测 `Connection timed out`),
        重启隧道 unit 救不回来 ⇒ 唯一有效的自愈是重启 wg-quick@wg-tsproxy 本身。

    判据: 「观测窗口内 rx 没有增长」**且**「handshake 超过 WG_HANDSHAKE_STALE_SEC 未刷新」。
    ⚠ 只看 rx 不看 tx: keepalive 是本机主动发的 ⇒ tx 每 15s 必增长,
      用总量判断「流量还在走」会永远判定为活着。
    """

    # 固定基准 epoch(与真实时间无关), 便于确定性地驱动观测窗口
    BASE = 1_800_000_000
    WINDOW = 180  # 与脚本里的 WG_STALL_WINDOW_SEC 一致

    def _peer(self, hs: int, rx: int, tx: int = 2000) -> str:
        return WG_PEER_TEMPLATE.format(hs=hs, rx=rx, tx=tx)

    def _env(self, hs: int, rx: int, **extra) -> dict:
        env = {
            "FAKE_WG_PEER_LINE": self._peer(hs, rx),
            "FAKE_SOCKS_CODES": "17891=200,17892=200,17893=200",
            "FAKE_PROXY_CODE": "302",
            "FAKE_ACTIVE_TS": _local_ts(-600),
        }
        env.update(extra)
        return env

    def _wg_restarts(self) -> int:
        return self._restart_count("wg-quick@wg-tsproxy.service")

    def test_healthy_wg_session_is_never_restarted(self):
        """会话活着(handshake 新鲜 + rx 增长)⇒ 绝不重启 wg-quick。"""
        out = ""
        for step in range(5):
            now = self.BASE + step * self.WINDOW
            out = self._run(
                **self._env(
                    hs=now,  # handshake 随 rekey 刷新
                    rx=1000 + 100 * step,  # rx 在增长
                    FAKE_NOW=str(now),
                )
            )
        self.assertEqual(self._wg_restarts(), 0, "会话健康时不得重启 wg-quick")
        self.assertNotIn("停滞", out)

    def test_stalled_wg_session_restarts_wg_quick(self):
        """rx 不增长 + handshake 陈旧 ⇒ 连续两轮后重启 wg-quick。"""
        stale = self.BASE - 600
        out = ""
        for step in range(3):
            now = self.BASE + step * self.WINDOW
            out = self._run(
                **self._env(hs=stale, rx=1000, FAKE_NOW=str(now))
            )
        self.assertEqual(self._wg_restarts(), 1, "WG 会话停滞两轮后必须重启 wg-quick")
        self.assertIn("HEAL restarting wg-quick@wg-tsproxy.service", out)
        self.assertIn("consecutive_failures=2/2", out)

    def test_stall_needs_two_consecutive_rounds(self):
        """只判出一轮停滞时不得动手(防抖)。"""
        stale = self.BASE - 600
        out = ""
        for step in range(2):
            now = self.BASE + step * self.WINDOW
            out = self._run(**self._env(hs=stale, rx=1000, FAKE_NOW=str(now)))
        self.assertEqual(self._wg_restarts(), 0, "单轮停滞不得重启 wg-quick")
        self.assertIn("consecutive_failures=1/2", out)

    def test_wg_command_failure_is_fail_safe(self):
        """wg 命令失败 ⇒ 判「未知」而不是「死」⇒ 绝不重启。"""
        for step in range(4):
            now = self.BASE + step * self.WINDOW
            self._run(
                **self._env(
                    hs=self.BASE - 600,
                    rx=1000,
                    FAKE_NOW=str(now),
                    FAKE_WG_FAIL="1",
                )
            )
        self.assertEqual(self._wg_restarts(), 0, "wg 不可用时不得重启 wg-quick")
        self.assertFalse(
            (self.state / "wg-session.stall.fails").exists(),
            "证据不足时不得留下停滞计数",
        )

    def test_wg_without_peer_is_fail_safe(self):
        """dump 里没有 peer ⇒ 同样判「未知」⇒ 绝不重启。"""
        for step in range(4):
            now = self.BASE + step * self.WINDOW
            self._run(
                **self._env(
                    hs=self.BASE - 600,
                    rx=1000,
                    FAKE_NOW=str(now),
                    FAKE_WG_NO_PEER="1",
                )
            )
        self.assertEqual(self._wg_restarts(), 0, "没有 peer 时不得重启 wg-quick")

    def test_second_wg_restart_is_blocked_by_cooldown(self):
        """两次 WG 重启之间必须隔够冷却期, 防止重启风暴。"""
        stale = self.BASE - 600
        for step in range(3):
            now = self.BASE + step * self.WINDOW
            self._run(**self._env(hs=stale, rx=1000, FAKE_NOW=str(now)))
        self.assertEqual(self._wg_restarts(), 1)
        out = ""
        for step in range(3):
            now = self.BASE + 3 * self.WINDOW + step * self.WINDOW
            out = self._run(**self._env(hs=stale, rx=1000, FAKE_NOW=str(now)))
        self.assertEqual(self._wg_restarts(), 1, "冷却期内不得再次重启 wg-quick")
        self.assertIn("冷却期", out)

    def test_recovery_clears_stall_counter(self):
        """会话恢复(重新有 rx 增长)⇒ 停滞计数清零并报 RECOVERED。"""
        stale = self.BASE - 600
        for step in range(2):
            now = self.BASE + step * self.WINDOW
            self._run(**self._env(hs=stale, rx=1000, FAKE_NOW=str(now)))
        self.assertTrue((self.state / "wg-session.stall.fails").exists())
        now = self.BASE + 2 * self.WINDOW
        out = self._run(**self._env(hs=now, rx=5000, FAKE_NOW=str(now)))
        self.assertIn("RECOVERED wg session wg-tsproxy", out)
        self.assertFalse(
            (self.state / "wg-session.stall.fails").exists(),
            "恢复后必须清零停滞计数",
        )

    def test_wg_stall_self_heal_does_not_depend_on_tunnel_unit_state(self):
        """隧道 unit 非 active 时, WG 自愈仍必须发生。

        依据: 隧道 unit 非 active ⇒ watchdog 按 P2 交回 systemd; 但若 WG 会话本身死了,
        systemd 把隧道重启一百次也建不起连接 ⇒ WG 修复不能依赖隧道 unit 的状态。
        """
        stale = self.BASE - 600
        for step in range(3):
            now = self.BASE + step * self.WINDOW
            self._run(
                **self._env(
                    hs=stale,
                    rx=1000,
                    FAKE_NOW=str(now),
                    FAKE_INACTIVE_UNITS="ts-proxy-tunnel-wg-hk.service",
                )
            )
        self.assertEqual(self._wg_restarts(), 1, "WG 自愈不得依赖隧道 unit 的状态")
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-wg-hk.service"),
            0,
            "隧道 unit 非 active 时不得被 watchdog 重启",
        )

    def test_wg_stall_thresholds_are_constants(self):
        """四个门槛必须常量化, 便于现场按机器调整。"""
        src = _read_watchdog()
        self.assertRegex(src, r"(?m)^WG_HANDSHAKE_STALE_SEC=180$")
        self.assertRegex(src, r"(?m)^WG_STALL_WINDOW_SEC=180$")
        self.assertRegex(src, r"(?m)^WG_STALL_THRESHOLD=2$")
        self.assertRegex(src, r"(?m)^WG_MIN_RESTART_INTERVAL=600$")

    def test_old_ineffective_wg_guard_is_gone(self):
        """v2 那行「is-active 为真就永远不重启」的守卫必须被移除。

        wg-quick@wg-tsproxy 是 oneshot 型 unit, 稳态就是 active(exited)
        ⇒ `systemctl is-active --quiet wg-quick@wg-tsproxy.service || systemctl restart ...`
        的重启分支从不执行。
        """
        code = "\n".join(
            line for line in _read_watchdog().splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotRegex(
            code,
            r"is-active\s+--quiet\s+wg-quick@wg-tsproxy\.service\s*\|\|",
            "不得再用 is-active 当作 WG 需重启的判据(oneshot 型 unit 永远 active)",
        )

    def test_stall_judgement_uses_rx_not_total_transfer(self):
        """停滞判据必须只看 rx。

        keepalive 是本机主动发的 ⇒ tx 每 15s 必增长;
        若用 rx+tx 的总量判断「流量还在走」, 会永远判定为活着 ⇒ 停滞永远测不出来。
        """
        code = "\n".join(
            line for line in _read_watchdog().splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotRegex(
            code,
            r"wg_total=\$\(\(wg_rx\s*\+\s*wg_tx\)\)",
            "停滞判据不得用 rx+tx 总量",
        )
        self.assertRegex(code, r'wg_total="\$wg_rx"', "停滞判据必须只看 rx")

    def test_unit_presence_must_not_rely_on_list_unit_files(self):
        """「装没装」必须用 show -p LoadState 判, 不得用 list-unit-files。

        wg-quick@wg-tsproxy 是**模板实例**: 实测真机
        `systemctl list-unit-files "wg-quick@wg-tsproxy.service" --no-legend` 返回
        **空且 exit 1** ⇒ 用 list-unit-files 判会把模板实例误判成「没装」
        ⇒ 整段 WG 检测被静默跳过 ⇒ 停滞永远不会被发现。
        ⚠ 这个坑是**真机干跑**才暴露的(假 systemctl 原本对任何 unit 都回 enabled)。
        """
        code = "\n".join(
            line for line in _read_watchdog().splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotRegex(
            code,
            r"list-unit-files",
            "unit_installed 不得再用 list-unit-files(模板实例不在其中列出)",
        )
        self.assertRegex(code, r"--property=LoadState", "必须用 show -p LoadState 判定 unit 是否装在机器上")

    def test_template_instance_is_still_detected_as_installed(self):
        """模板实例必须被判为「已安装」⇒ WG 检测段不得被跳过。"""
        out = self._run(
            **self._env(
                hs=self.BASE,
                rx=1000,
                FAKE_NOW=str(self.BASE),
            )
        )
        self.assertTrue(
            (self.state / "wg-session.observation").exists(),
            "模板实例必须被识别为已安装, 否则 WG 观测不会落盘",
        )
        self.assertNotIn("取不到会话观测", out)


class WatchdogRetirementMarkerTests(_FakeWatchdogEnv):
    """退役标记契约: 代理被**刻意**停掉后, 看门狗不许把它再拉回来。

    背景 (2026-12-10 真机事故, unit-ops-01 / 192.168.77.31):
        那台机上的代理实例**没有任何上游**(声明的上游 SOCKS 端口从未真正监听过,
        隧道 unit 显示 active 但 SSH 一直连接超时)⇒ 端口开着但一律 000 = 纯黑洞。
        把它 stop+disable 之后, 本机 ts-proxy-watchdog.timer(每 2 分钟)又把它
        拉了起来 ⇒ 站点有一半机器指着它 ⇒ 集体掉线。
        ⇒ 根因不是「停错了」, 而是**看门狗不懂「退役」**。
        ⇒ 契约: 退役必须留下机器可读的标记, 看门狗见到标记就什么都不做。
    """

    def _all_failing(self, **extra: str) -> dict:
        """隧道全失败 + 代理端到端全失败(最容易被自愈动作命中的场面)。"""
        env = {
            "FAKE_SOCKS_CODES": "17891=000,17892=000,17893=000",
            "FAKE_PROXY_CODE": "000",
        }
        env.update(extra)
        return env

    def test_retired_marker_makes_watchdog_a_complete_no_op(self):
        """标记存在 ⇒ 代理/隧道/WG 一律不动, 且脚本正常退出(退出码 0)。"""
        marker = self.root / "ts-controlplane-proxy.retired"
        marker.write_text("proxy retired 2026-12-10\n", encoding="utf-8")
        out = self._run(**self._all_failing(TS_PROXY_RETIRED_MARKER=str(marker)))
        self.assertIn("RETIRED", out)
        self.assertNotIn("RESTART", self._calls(), "退役机上看门狗不许重启任何东西")
        self.assertNotIn("HEAL", out, "退役机上看门狗不许执行任何自愈动作")

    def test_retired_marker_blocks_proxy_resurrection(self):
        """代理被刻意停掉(inactive)⇒ 没有标记时会被拉起; 有标记时**不许**拉起。

        这条是事故的最小复现: v1 看门狗的「inactive 就 restart」一刀。
        """
        marker = self.root / "ts-controlplane-proxy.retired"
        marker.write_text("retired\n", encoding="utf-8")
        env = self._all_failing(TS_PROXY_RETIRED_MARKER=str(marker))
        env["FAKE_INACTIVE_UNITS"] = "ts-controlplane-proxy.service"
        out = self._run(**env)
        self.assertNotIn("ts-controlplane-proxy.service inactive; restarting", out)
        self.assertEqual(self._restart_count("ts-controlplane-proxy.service"), 0)

    def test_without_marker_watchdog_still_heals(self):
        """没有标记 ⇒ 看门狗照旧自愈(别把这条做成「一律不动」的假修复)。"""
        marker = self.root / "absent.marker"
        env = self._all_failing(TS_PROXY_RETIRED_MARKER=str(marker))
        env["FAKE_INACTIVE_UNITS"] = "ts-controlplane-proxy.service"
        out = self._run(**env)
        self.assertNotIn("RETIRED", out)
        self.assertIn("ts-controlplane-proxy.service inactive; restarting", out)
        self.assertEqual(self._restart_count("ts-controlplane-proxy.service"), 1)

    def test_retirement_marker_default_path_is_documented(self):
        """默认标记路径必须在脚本里写死且可被环境变量覆盖(测试与多实例场景)。"""
        text = _read_watchdog()
        self.assertIn("TS_PROXY_RETIRED_MARKER", text)
        self.assertIn("/etc/ts-controlplane-proxy.retired", text)



class WatchdogSiteEgressGateTests(_FakeWatchdogEnv):
    """v4: 判据从「unit active」改成「端口在听 + e2e 探针」, 并加「站点出口可达性」闸。

    背景 (2026-12-18 16:4x 真机事故, 单位站整站断网):
        三条隧道 unit `systemctl is-active` 全是 **active**, 但三个 SOCKS 端口
        **一个都没在听**(ssh 卡在「连接超时 → exit 255 → Restart=always」循环里)。
        旧判据: 「探测失败 + unit active 满 120s + 连续失败 3 次」⇒ watchdog 主动 restart
        ⇒ 而站点**根本没有出口**时 SSH 连 VPS 都到不了 ⇒ 每 300s 一次的重启
        **永远不可能成功** ⇒ 重启风暴(2026-12-08 触发腾讯云云镜封 IP 的同款形状)。

    v4 的止血点:
        ① 站点出口不可达 ⇒ 一律不重启(隧道与代理都是), 只报事实;
        ② 端口在听与否单独探、单独报 ⇒ 「active 但服务没起」不再被含糊成探测失败。
    """

    def _all_tunnels_failing(self, **extra) -> dict:
        env = {
            "FAKE_SOCKS_CODES": "17891=000,17892=000,17893=000",
            "FAKE_PROXY_CODE": "302",
            "FAKE_ACTIVE_TS": _local_ts(-600),
        }
        env.update(extra)
        return env

    def test_site_egress_down_blocks_tunnel_restart(self):
        """出口不可达 ⇒ 隧道一律不重启(即使 unit active 且连续失败已过阈值)。"""
        env = self._all_tunnels_failing(FAKE_EGRESS_CODE="000")
        out = ""
        for _ in range(4):
            out = self._run(**env)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"),
            0,
            "站点出口不可达时不得重启隧道(重启也不可能成功)",
        )
        self.assertEqual(self._restart_count("ts-proxy-tunnel-wg-hk.service"), 0)
        self.assertEqual(self._restart_count("ts-proxy-tunnel-hk.service"), 0)
        self.assertIn("站点出口不可达", out)
        self.assertIn("skip restart ts-proxy-tunnel-sv.service", out)

    def test_site_egress_down_blocks_proxy_restart(self):
        """出口不可达 ⇒ 代理也不重启(上游全断时重启代理救不回出网能力)。"""
        env = {
            "FAKE_SOCKS_CODES": "17891=200,17892=200,17893=200",
            "FAKE_PROXY_CODE": "000",
            "FAKE_EGRESS_CODE": "000",
        }
        out = ""
        for _ in range(3):
            out = self._run(**env)
        self.assertEqual(
            self._restart_count("ts-controlplane-proxy.service"),
            0,
            "站点出口不可达时不得重启代理",
        )
        self.assertIn("skip restart ts-controlplane-proxy.service", out)

    def test_site_egress_up_keeps_healing(self):
        """出口可达时行为不变(别把这条做成「一律不重启」的假修复)。"""
        env = self._all_tunnels_failing()
        for _ in range(3):
            self._run(**env)
        self.assertEqual(self._restart_count("ts-proxy-tunnel-sv.service"), 1)

    def test_connection_refused_is_reported_as_port_not_listening(self):
        """curl 退出码 7(连不上) ⇒ 必须报「端口未监听」(unit active 是假绿)。"""
        env = self._all_tunnels_failing(FAKE_SOCKS_RCS="17891=7,17892=7,17893=7")
        out = self._run(**env)
        self.assertIn("(socks5:17891 HTTP 000)", out)
        self.assertIn("端口未监听", out)
        self.assertIn("unit active 但服务没起", out)

    def test_handshake_failure_is_reported_as_port_listening(self):
        """curl 退出码 97(握手失败) ⇒ 端口在听 ⇒ 报「端口在听但探针失败」。"""
        env = self._all_tunnels_failing(FAKE_SOCKS_RCS="17891=97,17892=97,17893=97")
        out = self._run(**env)
        self.assertIn("端口在听但探针失败", out)
        self.assertNotIn("端口未监听", out)

    def test_proxy_restart_cooldown_prevents_restart_storm_and_recovers_after_interval(self):
        """代理持续 e2e 失败且出口可达：冷却期内只重启 1 次（不清计数），过冷却期立即再自愈。"""
        base = {
            "FAKE_PROXY_CODE": "000",
            "FAKE_SOCKS_CODES": "17891=200,17892=200,17893=200",
            "FAKE_EGRESS_CODE": "200",
        }
        for _ in range(8):
            self._run(**dict(base, FAKE_NOW="1000000"))
        self.assertEqual(
            self._restart_count("ts-controlplane-proxy.service"), 1,
            "冷却期内反复失败不得反复重启代理进程",
        )
        # 冷却期满（+400s）后，无需重新攒阈值应立即再执行一次自愈
        self._run(**dict(base, FAKE_NOW="1000400"))
        self.assertEqual(
            self._restart_count("ts-controlplane-proxy.service"), 2,
            "冷却期满后应立即恢复自愈（未重置失败计数）",
        )

    def test_fallback_egress_url_prevents_false_no_egress_verdict(self):
        """主出口探针单点 000、但备用纯 IP 探针可达 ⇒ 出口判可达、隧道自愈照常执行。"""
        env = self._all_tunnels_failing(
            FAKE_EGRESS_CODE="000", FAKE_SOCKS_CODE="404",
        )
        for _ in range(3):
            self._run(**env)
        self.assertEqual(
            self._restart_count("ts-proxy-tunnel-sv.service"), 1,
            "主探针单点失败但备用探针可达时，不应误判全站无出口而阻断自愈",
        )

    def test_fallback_egress_urls_also_use_ip_literals(self):
        src = _read_watchdog()
        self.assertRegex(
            src,
            r'SITE_EGRESS_PROBE_FALLBACK_URLS="\$\{SITE_EGRESS_PROBE_FALLBACK_URLS:-http://\d+\.\d+\.\d+\.\d+/\}"',
            "备用出口探针默认同样必须为纯 IP 字面量",
        )

    def test_egress_probe_uses_ip_literal(self):
        """出口探针必须用 IP 字面量(站点 DNS 坏了, 用域名会被误判成「没出口」)。"""
        src = _read_watchdog()
        self.assertRegex(
            src,
            r'SITE_EGRESS_PROBE_URL="\$\{SITE_EGRESS_PROBE_URL:-http://\d+\.\d+\.\d+\.\d+/}"',
            "出口探针必须默认用 IP 字面量(不能是域名)",
        )

    def test_port_state_comes_from_curl_exit_code_not_a_second_connect(self):
        """端口状态必须来自 curl 退出码, 不得再做第二次独立连接尝试。

        理由: 独立探针在端口被丢包或 accept 队列积压时会**阻塞到系统连接超时**
        ⇒ 2026-12-18 实测让 watchdog 整轮挂起 120s(它每分钟跑一次, 不可接受)。
        """
        # 只看可执行代码: 注释里可以保留「曾用 /dev/tcp」的历史说明
        code = "\n".join(
            line for line in _read_watchdog().splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("/dev/tcp", code, "不得使用 /dev/tcp 独立探端口(会阻塞到系统超时)")
        self.assertRegex(code, r"curl_rc=\$\?", "必须捕获 curl 退出码")
        self.assertRegex(
            code,
            r"curl_rc\s*==\s*7",
            "退出码 7(CURLE_COULDNT_CONNECT) 必须映射为「端口未监听」",
        )

class WatchdogCurlProxyBypassTests(unittest.TestCase):
    def test_script_pins_noproxy_for_all_curl_probes(self):
        lines = [
            line for line in _read_watchdog().splitlines() if not line.lstrip().startswith("#")
        ]
        code = "\n".join(lines)
        self.assertIn("--noproxy '*'", code, "出口直连探针必须 --noproxy '*' 防 http_proxy 环境干扰")
        code_compact = re.sub(r"\\\n\s*", " ", code)
        socks_cmds = [l for l in code_compact.splitlines() if "curl" in l and "--socks5-hostname" in l]
        proxy_cmds = [l for l in code_compact.splitlines() if "curl" in l and "--proxy " in l]
        self.assertTrue(socks_cmds and proxy_cmds)
        for cmd in socks_cmds + proxy_cmds:
            self.assertIn('--noproxy ""', cmd, f"代理/SOCKS 探针必须 --noproxy 空值防 NO_PROXY 绕过: {cmd}")

    def test_real_curl_noproxy_empty_prevents_no_proxy_bypass(self):
        import http.server
        import threading

        hits = {"proxy": 0, "target": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("http://"):
                    hits["proxy"] += 1
                    self.send_response(302)
                else:
                    hits["target"] += 1
                    self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        srv_p = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        srv_t = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        for srv in (srv_p, srv_t):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        env = dict(os.environ)
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        env["NO_PROXY"] = "127.0.0.1"
        env["no_proxy"] = "127.0.0.1"
        purl = f"http://127.0.0.1:{srv_p.server_address[1]}"
        turl = f"http://127.0.0.1:{srv_t.server_address[1]}/"
        try:
            r1 = subprocess.run(
                ["curl", "-sS", "--max-time", "4", "--proxy", purl, "-o", "/dev/null", "-w", "%{http_code}", turl],
                check=False, timeout=6, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
            )
            self.assertEqual(hits["target"], 1, "对照组应验证 NO_PROXY 确实让 curl 绕过 --proxy 直连")
            self.assertNotEqual(hits["proxy"], 1)

            r2 = subprocess.run(
                ["curl", "-sS", "--max-time", "4", "--proxy", purl, "--noproxy", "", "-o", "/dev/null", "-w", "%{http_code}", turl],
                check=False, timeout=6, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
            )
            self.assertEqual(r1.stdout, "200")
            self.assertEqual(r2.stdout, "302", r2.stderr)
            self.assertEqual(hits["proxy"], 1, "带 --noproxy '' 后请求必须真实经过代理")
        finally:
            for srv in (srv_p, srv_t):
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
