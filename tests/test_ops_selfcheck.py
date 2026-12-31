"""ops_selfcheck 的判据测试。

## 为什么这个测试重要
自检工具最大的风险是「永远报 OK」—— 那就等于没有自检。
所以测试重点不是"能跑"，而是：
  1. **该报的必须报**（负向验证）
  2. **不该报的不能误报**（正向验证）
  3. 阈值有依据，不是随手数字

实测踩过的四个误报都在这里锁住：
  - cron 脚本检查抓到相对路径
  - serve 检查用了全线注册表（含别的机器）
  - ssh() 把 stderr 拼进 stdout（setlocale 警告污染 http_code）
  - 网关已 TLS + basic auth，不能假设 80 明文可达
"""
from __future__ import annotations

import unittest

from tools import ops_selfcheck as sc


class NoiseThresholdTest(unittest.TestCase):
    """永久噪声判据：> 168h（7 天）。"""

    def test_seven_days_is_threshold(self):
        self.assertEqual(sc.NOISE_HOURS, 168)

    def test_below_threshold_not_noise(self):
        for age in (1, 24, 100, 167.9):
            self.assertFalse(age > sc.NOISE_HOURS, f"{age}h 不该算永久噪声")

    def test_above_threshold_is_noise(self):
        # 实测真实值：bwg2 290h、embp2014 183h
        for age in (168.1, 183, 290):
            self.assertTrue(age > sc.NOISE_HOURS, f"{age}h 应算永久噪声")


class FreshnessThresholdTest(unittest.TestCase):
    """产出新鲜度阈值：每项都有自己的容差，不是一个数字通吃。"""

    def test_thresholds_differ_by_cadence(self):
        # 采集 5min -> state 15min（3x 容差）
        # 对账 30min -> inventory 45min（1.5x 容差）
        self.assertEqual(sc.STATE_FILES["state.json"], 15)
        self.assertEqual(sc.STATE_FILES["service-inventory.json"], 45)
        self.assertLess(sc.STATE_FILES["state.json"],
                        sc.STATE_FILES["service-inventory.json"],
                        "高频产出应有更严的新鲜度阈值")

    def test_all_state_files_have_limits(self):
        for fn, limit in sc.STATE_FILES.items():
            self.assertIsInstance(limit, int)
            self.assertGreater(limit, 0, f"{fn} 的阈值必须为正")


class RegistryScopeTest(unittest.TestCase):
    """serve/VIP 期望集只能来自**本机**的服务。

    实测误报：registry 是全线注册表，不加 host 过滤会把别的机器的
    端口（3100/8090/9090/9093/9099/9100/9210）算成"缺失"。
    """

    def test_expected_only_includes_this_host(self):
        ports, vips = sc.expected_from_registry()
        # 2026-12-21：中枢已迁到 unit-ops-01（注册表 host 名），期望集按它算
        for p in (3000, 18633, 18634, 18636, 18637, 18690, 9100):
            self.assertIn(p, ports, f"中枢端口 {p} 应在期望集里")
        # 别的机器的端口不该出现
        # （9100 随 genesis-metrics-exporter 迁到 unit-ops-01，已不属于"别的机器"）
        for p in (3100, 8090, 9090, 9093, 9099, 9210, 8766):
            self.assertNotIn(p, ports, f"端口 {p} 属别的机器，不该算本机缺失")

    def test_expected_vips_present(self):
        _, vips = sc.expected_from_registry()
        for v in ("svc:ops-console", "svc:hawkui-fleet", "svc:world-observatory",
                  "svc:services-api", "svc:fleet-hub", "svc:model-fleet",
                  "svc:genesis-metrics-exporter"):
            self.assertIn(v, vips, f"{v} 应在 VIP 期望集里")

    def test_expected_stopped_serve_not_counted(self):
        """expected=stopped 的 serve 条目不得计入本机期望（避免误报缺失/误发布）。"""
        ports, _ = sc.expected_from_registry()
        # hawkui-fleet-standby (unit-mac-04:3001) 是 expected=stopped 且非本机；
        # 本机上若未来出现 expected=stopped 也不应计入。用合成注册表精确验证。
        import tempfile, pathlib
        body = b"""
[[service]]
name = "live"
host = "unit-mac-03"
local_port = 3000
expose = "serve"
protocol = "http"

[[service]]
name = "drill"
host = "unit-mac-03"
local_port = 3001
expose = "serve"
expected = "stopped"
protocol = "http"
"""
        with tempfile.TemporaryDirectory() as td:
            reg = pathlib.Path(td) / "r.toml"
            reg.write_bytes(body)
            old = sc.REGISTRY
            sc.REGISTRY = reg
            try:
                # 合成注册表用 unit-mac-03 作 host，故显式传 host 参数
                # （工具默认已随中枢迁移改为 unit-ops-01）
                ports2, _ = sc.expected_from_registry("unit-mac-03")
            finally:
                sc.REGISTRY = old
        self.assertIn(3000, ports2)
        self.assertNotIn(3001, ports2, "expected=stopped 不得计入 serve 期望")


class ReadinessCoverageTest(unittest.TestCase):
    """自检必须覆盖 /readiness —— 它是复核方的免认证通道。

    若它挂了而自检不报，复核方会在无告知的情况下失去核验能力。
    """

    def test_selfcheck_checks_readiness(self):
        import pathlib as _pl
        src = _pl.Path(sc.__file__).read_text(encoding="utf-8")
        self.assertIn("/readiness", src,
                      "自检必须检查 /readiness（复核方的免认证通道）")


class HttpCodeParsingTest(unittest.TestCase):
    """http_code 只能认结尾 3 位数字。

    实测处罚：远端 shell 的 setlocale 警告混进输出后，
    用 out.strip()[-3:] 会截到 "ory"（Authorization Required 的尾巴）。
    """
    import re as _re

    def _parse(self, raw: str) -> str:
        m = self._re.search(r"(\d{3})\s*$", raw.strip())
        return m.group(1) if m else "ERR"

    def test_clean_code(self):
        self.assertEqual(self._parse("200"), "200")

    def test_warning_before_code(self):
        # 实测形态：警告在 stdout 里，码在最后
        raw = "bash: warning: setlocale: LC_ALL\n200\n"
        self.assertEqual(self._parse(raw), "200")

    def test_error_page_fragment_not_mistaken_for_code(self):
        # 不能把 "401 Authorization Required" 的尾巴当成码
        raw = "<title>401 Authorization Required</title>"
        got = self._parse(raw)
        self.assertNotEqual(got, "ory")
        self.assertEqual(got, "ERR")

    def test_connection_refused(self):
        self.assertEqual(self._parse("000"), "000")


class ObservationFailClosedTest(unittest.TestCase):
    """观测面 /api/observe 的 fail-closed 判据（codex 第三轮 2.4）。

    实测回归：ob 非空但 services_registry.items=[] 时，原逻辑
    blind/down/degraded 全为 0、if items and ... 不触发 ⇒ 零 problems
    ⇒ verdict=OK ⇒ run-selfcheck 调 resolve 清掉告警 —— 即"观测数据全空
    却报健康"。与空对象 {} 的 fail-closed 保护必须一致。
    """

    def _verdict_with_observe(self, payload):
        import io
        import json
        import os
        import tempfile
        from unittest import mock
        import time as _t

        # ⚠ 2026-12-21：ssh() 新增 retries 参数（站点 tailnet 抖动 ⇒ 连接层失败有界重试）
        #   ⇒ 桩函数必须一起收下这个 kwarg，否则 mock 会直接 TypeError。
        def fake_ssh(host, cmd, timeout=25, retries=2):
            if '/api/observe' in cmd:
                return 0, payload
            if 'crontab -l' in cmd and 'grep -vE' in cmd:
                return 0, ''
            if '$HOME/.local/state/fleet-ops' in cmd and 'tail -1' in cmd:
                return 0, json.dumps({'ts': _t.time()})
            if '$HOME/.local/state/fleet-ops' in cmd:
                return 0, '1'
            if 'serve status' in cmd:
                return 0, '{}'
            if '/v1/alerts' in cmd:
                return 0, '{"firing": [], "firing_count": 0}'
            if '/console-health' in cmd or '/readiness' in cmd or '/healthz' in cmd:
                return 0, '200'
            if '100.106.3.109' in cmd:
                return 0, '200'
            return 0, ''

        buf = io.StringIO()
        # 测试不得读取真实 HOME 下的 tskey，否则会触发 vip_health 的外部探测，
        # 让结果依赖本机凭据并最长等待 240 秒。生产路径保持不变，这里只隔离测试环境。
        with tempfile.TemporaryDirectory() as isolated_home, \
             mock.patch.dict(os.environ, {'HOME': isolated_home}), \
             mock.patch.object(sc, 'ssh', side_effect=fake_ssh), \
             mock.patch.object(sc, 'expected_from_registry', return_value=(set(), set())), \
             mock.patch.object(sc, 'http_code', return_value='200'), \
             mock.patch.object(sc, 'get_json', return_value={}), \
             mock.patch('sys.argv', ['x', '--json']), \
             mock.patch('sys.stdout', buf):
            sc.main()
        return json.loads(buf.getvalue())

    def test_empty_dict_is_issues(self):
        r = self._verdict_with_observe('{}')
        self.assertEqual(r['verdict'], 'ISSUES')
        self.assertTrue(any('观测面' in p for p in r['problems']))

    def test_empty_items_list_is_issues(self):
        """回归：非空 JSON 但 items=[] —— 必须 fail-closed，不能 OK。"""
        r = self._verdict_with_observe('{"services_registry": {"items": []}}')
        self.assertEqual(r['verdict'], 'ISSUES',
                         f'空 items 必须 fail-closed，实际 problems={r["problems"]}')
        self.assertTrue(any('观测面' in p for p in r['problems']),
                        f'必须给出观测面无有效数据的 problem: {r["problems"]}')

    def test_missing_services_registry_key_is_issues(self):
        r = self._verdict_with_observe('{"other": 1}')
        self.assertEqual(r['verdict'], 'ISSUES')
        self.assertTrue(any('观测面' in p for p in r['problems']))

class GatewayProbeCommandTest(unittest.TestCase):
    """4.9 判据的远端命令必须让**远端 shell** 展开 h / p / e 这几个变量。

    回归（2026-12-21 实测）：命令里的美元符号被写成反斜杠+美元 ⇒ 远端收到的是
    字面量 "$h" ⇒ nc 去连一个名叫 "$h" 的主机 ⇒ 永远失败；echo 打出字面量 "$e"
    ⇒ 状态键与端点对不上 ⇒ **4.9 判据从未真正探过后端**（表现恒为 UNKNOWN）。
    本类用**真跑该命令**（桩 nc）锁死这条。
    """

    EPS = [("ops_console_be", "primary", "100.111.221.105", 18634)]

    def _run(self, nc_exit):
        """跑一次探针命令；桩 nc 把**收到的实参**写进文件供断言。

        桩必须校验参数顺序：真实 nc 拿到「host=端口、port=IP」会直接报
        「port number invalid」⇒ 探针恒 DOWN；而一个只看退出码的桩会把
        这种颠倒放过去 ⇒ 所以桩要记录实参。
        """
        import os
        import subprocess
        import tempfile

        nl = chr(10)
        self.nc_args = ""
        with tempfile.TemporaryDirectory() as d:
            stub = os.path.join(d, "nc")
            rec = os.path.join(d, "nc.args")
            with open(stub, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh" + nl
                        + 'echo "$@" > ' + rec + nl
                        + "exit %d" % nc_exit + nl)
            os.chmod(stub, 0o755)
            env = dict(os.environ)
            env["PATH"] = d + os.pathsep + env.get("PATH", "")
            cmd = sc.backend_probe_cmd(self.EPS, rounds=1, gap=0)
            p = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL, env=env)
            if os.path.exists(rec):
                with open(rec, encoding="utf-8") as f:
                    self.nc_args = f.read().strip()
            return p.stdout.strip()

    def test_command_keeps_shell_vars_for_remote_shell(self):
        cmd = sc.backend_probe_cmd(self.EPS)
        self.assertNotIn(chr(92) + "$", cmd,
                         "命令里出现反斜杠+美元 ⇒ 远端 bash 收到字面量 $h/$e ⇒ 探针失效")
        self.assertIn("$h $p", cmd)
        self.assertIn("echo OK $r $e", cmd)
        self.assertIn("100.111.221.105:18634", cmd)

    def test_reachable_backend_reports_ok(self):
        self.assertEqual(self._run(0), "OK 1 100.111.221.105:18634")

    def test_unreachable_backend_reports_down(self):
        self.assertEqual(self._run(1), "DOWN 1 100.111.221.105:18634")

    def test_probe_passes_host_then_port_in_that_order(self):
        """桩 nc 收到的实参必须是「host 在前、port 在后」。

        ⚠ 2026-12-21 实测踩过：命令里写成 p=...%:* / h=...#*: ⇒ host 与 port
        **颠倒** ⇒ 真实 nc 报「port number invalid」⇒ 4.9 判据恒 DOWN，
        而只看退出码的桩测试放过去了。本条用「桩记录实参」锁死顺序。
        """
        self._run(0)
        args = self.nc_args.split()
        self.assertEqual(args[-2:], ["100.111.221.105", "18634"],
                         f"nc 实参顺序错了（host 必须在 port 前）：{args}")


class ProtectedPathCheckTest(unittest.TestCase):
    """受保护路径（/services）的只读核验（2026-12-22 新增）。

    ## 为什么单独立一组
    `/readiness` 与 `/healthz` 是**免认证**通道 ⇒ 只能证明「网关活着」；
    真正承载业务的是受 basic auth 保护的 `/services`、`/v1/*`、`/`。
    备用位扩到 3/5 之后，「主挂时受保护路径会不会落到备用」是**待验证**项，
    而验证它需要网关口令 ⇒ 判据必须能区分三种状态：
    **已核验通过 / 已核验不通过 / 未核验（无凭据）** ——
    尤其不能把「无凭据」静默当成「通过」（那就是假绿）。
    """

    def test_without_credential_reports_not_verified(self):
        st, detail = sc.check_protected_path("ops@gw", "https://127.0.0.1:8443", "")
        self.assertEqual(st, "no-credential")
        self.assertIn("凭据", detail)

    def test_ok_when_services_list_is_returned(self):
        body = '{"services": [{"name": "a"}, {"name": "b"}]}'
        orig = sc.ssh_stdin
        sc.ssh_stdin = lambda *a, **k: (0, body + "\n__CODE__200")
        try:
            st, detail = sc.check_protected_path("ops@gw", "https://127.0.0.1:8443", "u:p")
        finally:
            sc.ssh_stdin = orig
        self.assertEqual(st, "ok")
        self.assertIn("2", detail)

    def test_bad_on_401(self):
        orig = sc.ssh_stdin
        sc.ssh_stdin = lambda *a, **k: (0, "\n__CODE__401")
        try:
            st, detail = sc.check_protected_path("ops@gw", "https://127.0.0.1:8443", "u:p")
        finally:
            sc.ssh_stdin = orig
        self.assertEqual(st, "bad")
        self.assertIn("401", detail)

    def test_bad_when_body_is_not_json(self):
        """200 但正文不是服务清单 ⇒ 不能算通过（否则是假绿）。"""
        orig = sc.ssh_stdin
        sc.ssh_stdin = lambda *a, **k: (0, "<html>404</html>\n__CODE__200")
        try:
            st, _detail = sc.check_protected_path("ops@gw", "https://127.0.0.1:8443", "u:p")
        finally:
            sc.ssh_stdin = orig
        self.assertEqual(st, "bad")


class SshStdinCredentialHygieneTest(unittest.TestCase):
    """凭据走 stdin：既不进 argv，也不被 ssh -n 关掉。"""

    def _capture(self):
        seen = {}

        class _P:
            returncode = 0
            stdout = "ok"
            stderr = ""

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            seen["kw"] = kw
            return _P()

        orig = sc.subprocess.run
        sc.subprocess.run = fake_run
        try:
            sc.ssh_stdin("ops@gw", "curl -K -", stdin_data='user = "u:p"\n')
        finally:
            sc.subprocess.run = orig
        return seen

    def test_credential_not_in_argv(self):
        seen = self._capture()
        argv = " ".join(seen["cmd"])
        self.assertNotIn("u:p", argv, "凭据不能出现在 argv 里")
        self.assertIn("u:p", seen["kw"].get("input", ""), "凭据必须走 stdin")

    def test_ssh_must_not_use_dash_n(self):
        """-n 会把 stdin 关掉 ⇒ 远端 curl -K - 读不到凭据。"""
        seen = self._capture()
        self.assertNotIn("-n", seen["cmd"], "ssh 不能加 -n（会关掉 stdin）")


if __name__ == "__main__":
    unittest.main()


class VipFallbackSourceNoteTest(unittest.TestCase):
    """vip_health 降级到本地注册表时，自检 info 必须如实标注来源。"""

    def test_fallback_source_is_surfaced(self):
        import io
        import json
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest import mock
        import time as _t

        def fake_ssh(host, cmd, timeout=25, retries=2):
            if '/api/observe' in cmd:
                return 0, '{"services_registry": {"items": [{"a": 1}]}, "services": {"items": [{"a": 1}]}}'
            if 'crontab -l' in cmd and 'grep -vE' in cmd:
                return 0, ''
            if '$HOME/.local/state/fleet-ops' in cmd and 'tail -1' in cmd:
                return 0, json.dumps({'ts': _t.time()})
            if '$HOME/.local/state/fleet-ops' in cmd:
                return 0, '1'
            if 'serve status' in cmd:
                return 0, '{}'
            if '/v1/alerts' in cmd:
                return 0, '{"firing": [], "firing_count": 0}'
            if '/console-health' in cmd or '/readiness' in cmd or '/healthz' in cmd:
                return 0, '200'
            if '100.106.3.109' in cmd:
                return 0, '200'
            return 0, ''

        def fake_subprocess_run(cmd, **kw):
            if any('vip_health.py' in str(c) for c in cmd):
                out = json.dumps([{"name": "svc:test-vip", "alive": True,
                                   "source": "registry-fallback"}])
                return subprocess.CompletedProcess(cmd, 0, out, '')
            return subprocess.CompletedProcess(cmd, 0, '', '')

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {'HOME': home}), \
             mock.patch.object(sc, 'ssh', side_effect=fake_ssh), \
             mock.patch.object(sc, 'expected_from_registry', return_value=(set(), set())), \
             mock.patch.object(sc, 'http_code', return_value='200'), \
             mock.patch.object(sc, 'get_json', return_value={}), \
             mock.patch.object(sc.subprocess, 'run', side_effect=fake_subprocess_run), \
             mock.patch('sys.argv', ['x', '--json']), \
             mock.patch('sys.stdout', buf):
            cred = Path(home) / '.config' / 'fleet-ops'
            cred.mkdir(parents=True)
            (cred / 'tskey').write_text('placeholder', encoding='utf-8')
            sc.main()
        r = json.loads(buf.getvalue())
        self.assertTrue(any('VIP 健康: 1/1 有响应' in i for i in r['info']), r['info'])
        self.assertTrue(any('本地注册表降级' in i for i in r['info']), r['info'])
        self.assertIn(r['verdict'], ('OK', 'ISSUES'))


class VipHealthInterpreterTest(unittest.TestCase):
    """vip_health 降级读注册表需要 tomllib（Python ≥3.11）。

    实测 2026-12-31：macOS 裸 python3 是 Xcode 3.9.6，既无 tomllib 也没装 tomli
    ⇒ ops_selfcheck 用它跑 vip_health 会 ModuleNotFoundError，VIP 健康误报「未核验」。
    """

    def test_skips_interpreter_without_tomllib(self):
        import subprocess
        from unittest import mock

        seen = []

        def fake_run(cmd, **kw):
            seen.append(cmd[0])
            rc = 0 if cmd[0].endswith("python3.13") else 1
            return subprocess.CompletedProcess(cmd, rc, "", "")

        with mock.patch.object(sc.sys, "executable", "/usr/bin/python3"), \
             mock.patch.object(sc.shutil, "which",
                               side_effect=lambda n: "/opt/homebrew/bin/" + n if n == "python3.13" else None), \
             mock.patch.object(sc.subprocess, "run", side_effect=fake_run):
            chosen = sc._vip_python()

        self.assertEqual(chosen, "/opt/homebrew/bin/python3.13")
        self.assertEqual(seen[0], "/usr/bin/python3")

    def test_falls_back_to_sys_executable_when_none_supports_tomllib(self):
        import subprocess
        from unittest import mock

        def fake_run(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with mock.patch.object(sc.sys, "executable", "/usr/bin/python3"), \
             mock.patch.object(sc.shutil, "which", return_value=None), \
             mock.patch.object(sc.subprocess, "run", side_effect=fake_run):
            chosen = sc._vip_python()

        self.assertEqual(chosen, "/usr/bin/python3")
