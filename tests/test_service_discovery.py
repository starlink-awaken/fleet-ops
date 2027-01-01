"""服务发现 / 服务清单对账的契约测试（2026-12-11 合并时补）。

背景：并发会话那批提交（`feat(discovery)` + `feat(inventory)`）带来 531+281 行**新代码**，
但**零测试** ⇒⇒ 行为没有任何东西锁着 ⇒ 这份用例把它们的口径钉住，尤其是
作者自己承认**修过的三个真 bug**：

1. 噪声过滤只在 loopback 生效 ⇒ 绑 wildcard 的 ControlCenter 漏网（71 → 62 项）
   ⇒ 现在必须**无条件**过滤。
2. `--max-nodes` 截断的是 hosts.toml 前 N 台（home-*），而注册表条目全在 unit-mac-*
   ⇒ OK 恒为 0 ⇒ 现在必须「注册表涉及的主机优先扫」。
3. serve 配置探测在首个候选 socket 上不报错返回空就退出 ⇒ 现在必须逐个试到拿到配置。

⇒ 断言全是 hermetic：假 subprocess / 假 socket / 纯函数，不碰真机、不联网。
"""
import importlib.util
import json
import os
import subprocess
import types
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


discover = _load("discover_services")
inventory = _load("service_inventory")
tasks = _load("task_inventory")
coverage = _load("audit-service-coverage")


# lsof -F pcn 的真实输出片段（p<pid> / c<command> / n<name>）
LSOF_OUTPUT = "\n".join([
    "p123",
    "cLM Studio",
    "n127.0.0.1:3000",
    "p123",
    "cLM Studio",
    "n127.0.0.1:3000",
    "p456",
    "cPython",
    "n*:8000",
]) + "\n"


class DiscoverServicesTests(unittest.TestCase):
    def test_bind_kind_classification(self):
        cases = {
            "127.0.0.1:3000": "loopback",
            "[::1]:3000": "loopback",
            "100.93.88.38:1234": "tailnet",
            "192.168.77.203:8000": "lan",
            "10.1.2.3:8000": "lan",
            "*:8000": "wildcard",
            "[fd7a:115c:a1e0::1]:80": "tailnet6",
            "8.8.8.8:53": "other",
        }
        for addr, want in cases.items():
            with self.subTest(addr=addr):
                self.assertEqual(discover.bind_kind(addr), want)

    def test_service_name_known_and_unknown(self):
        self.assertEqual(discover.service_name("LM Studio"), "lm-studio")
        self.assertEqual(discover.service_name("ollama"), "ollama")
        self.assertEqual(discover.service_name("some-unknown-bin"), "some-unknown-bin")

    def test_scan_merges_pids_and_labels_exposure(self):
        """同 (service, port, bind) 的多 PID 必须合并；暴露方式要分 serve / native / 无。"""
        serve_map = {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633"}
        with mock.patch.object(discover.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, LSOF_OUTPUT, "")), \
             mock.patch.object(discover, "scan_serve", return_value=serve_map):
            res = discover.scan()
        self.assertTrue(res["ok"])
        by_port = {s["port"]: s for s in res["services"]}
        self.assertEqual(by_port[3000]["exposed_via"], "serve")
        self.assertEqual(by_port[3000]["serve_target"], "http://127.0.0.1:3000")
        self.assertEqual(by_port[3000]["pids"], [123], "同一服务的多个 worker 进程必须合并成一个条目")
        self.assertEqual(by_port[8000]["exposed_via"], "native", "wildcard 绑定 = 对外暴露")
        self.assertEqual(by_port[8000]["bind_kind"], "wildcard")

    def test_scan_reports_serve_configured_without_listener(self):
        """「serve 有配置但本机无监听」是发现的核心信号，不许漏。"""
        with mock.patch.object(discover.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, LSOF_OUTPUT, "")), \
             mock.patch.object(discover, "scan_serve",
                               return_value={3000: "http://127.0.0.1:3000", 18633: "x"}):
            res = discover.scan()
        self.assertIn(18633, res["serve_without_listener"])
        self.assertNotIn(3000, res["serve_without_listener"], "在监听的端口不许算进缺失")

    def test_scan_serve_keeps_trying_until_non_empty_config(self):
        """锁 bug③：首个候选返回空配置时**不许**就此收手（早期版本直接 return 空）。"""
        calls = []

        def _fake_run(cmd, *args, **kwargs):
            calls.append(cmd)
            if len(calls) == 1:
                # 连上了，但这个 socket 上没有 serve 配置
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"Web": {}}), "")
            if len(calls) == 2:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(
                cmd, 0,
                json.dumps({"Web": {"hub.ts.net:3000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}),
                "")

        fake_os = types.SimpleNamespace(
            path=types.SimpleNamespace(exists=lambda p: True),
            environ={},  # TAILSCALE_SOCKET 未设 ⇒ 候选顺序确定
        )
        # ⚠ 2026-12-22 §5.9 二十五：解析缝也必须 fake。
        #   tailscale_runtime 重构后 scan_serve 先问 _resolve_ts_bin()；
        #   本机装了 tailscale 时它返回真路径 ⇒ 老 fake 够用；
        #   **CI runner 上没有 tailscale ⇒ 它返回 None ⇒ scan_serve 直接返回 {}**
        #   ⇒ 候选循环根本没跑 ⇒ 老用例在 CI 上必红（本地却绿）。
        #   ⇒ 这里把两个解析函数一起 fake 掉，用例就与本机装没装 tailscale 无关了。
        with mock.patch.object(discover.subprocess, "run", side_effect=_fake_run), \
             mock.patch.object(discover, "os", fake_os), \
             mock.patch.object(discover, "_resolve_ts_bin", return_value="/usr/bin/tailscale"), \
             mock.patch.object(discover, "_resolve_ts_socket", return_value=None):
            found = discover.scan_serve()
        self.assertEqual(found, {3000: "http://127.0.0.1:3000"})
        self.assertGreaterEqual(len(calls), 3, "必须逐个候选试到真的拿到配置为止")


class ServiceInventoryTests(unittest.TestCase):
    def test_noise_filter_is_unconditional(self):
        """锁 bug①：绑 wildcard 的系统进程（ControlCenter）必须算噪声，不许只看 loopback。"""
        wildcard_sys = {"port": 5000, "process": "ControlCenter", "service": "ControlCenter",
                        "bind_kind": "wildcard"}
        self.assertTrue(inventory.is_noise(wildcard_sys),
                        "ControlCenter 绑 wildcard 也必须算噪声")
        loopback_sys = {"port": 5000, "process": "rapportd", "service": "rapportd",
                        "bind_kind": "loopback"}
        self.assertTrue(inventory.is_noise(loopback_sys))

    def test_ephemeral_model_ports_are_noise(self):
        self.assertTrue(inventory.is_noise({"port": 51234, "process": "LM Studio",
                                             "service": "lm-studio"}))
        self.assertFalse(inventory.is_noise({"port": 3000, "process": "LM Studio",
                                              "service": "lm-studio"}),
                         "正式端口不许被当成临时端口")

    def test_reconcile_four_states(self):
        registry = {"service": [
            {"host": "unit-mac-03", "name": "hawkui", "local_port": 3000, "expose": "serve"},
            {"host": "unit-mac-03", "name": "stopped-one", "local_port": 18634,
             "expose": "serve", "expected": "stopped"},
            {"host": "unit-mac-03", "name": "ghost", "local_port": 18999, "expose": "serve"},
        ]}
        discoveries = [{
            "ok": True, "node": "unit-mac-03",
            "services": [
                {"port": 3000, "service": "hawkui", "process": "LM Studio",
                 "exposed_via": "serve", "bind_kind": "loopback"},
                {"port": 9999, "service": "rogue", "process": "rogue",
                 "exposed_via": "native", "bind_kind": "tailnet"},
            ],
        }]
        res = inventory.reconcile(discoveries, registry)
        rows = {(r["status"], r.get("port")): r for r in res["rows"]}
        self.assertIn(("OK", 3000), rows)
        self.assertIn(("UNREGISTERED", 9999), rows)
        self.assertIn(("MISSING", 18634), rows)
        self.assertTrue(rows[("MISSING", 18634)]["by_design"],
                        "expected=stopped 的缺失必须标成按设计停服")
        self.assertIn(("MISSING", 18999), rows)
        self.assertFalse(rows[("MISSING", 18999)].get("by_design", False),
                         "没写 expected 的缺失是**真缺失**，不许被当成按设计停服")

    def test_reconcile_normalizes_registry_host_alias(self):
        alias = {"home-mac-01": "control-01", "control-01": "control-01"}
        registry = {"service": [
            {"host": "home-mac-01", "name": "cockpit", "local_port": 8090, "expose": "serve"},
        ]}
        discoveries = [{
            "ok": True, "node": "control-01",
            "services": [
                {"port": 8090, "service": "cockpit", "process": "python3",
                 "exposed_via": "serve", "bind_kind": "loopback"},
            ],
        }]
        res = inventory.reconcile(discoveries, registry, alias)
        self.assertEqual(res["counts"].get("OK"), 1, f"alias 未归一导致 OK 失配: {res['counts']}")
        self.assertEqual(res["counts"].get("UNREGISTERED", 0), 0)

    def test_pick_targets_prioritizes_registry_host_alias(self):
        hosts_cfg = {"host": [
            {"id": "other-node", "access_name": "other-node", "status": "active"},
            {"id": "infra-ops-01", "access_name": "ops", "tailnet_name": "unit-ops-01", "status": "active"},
        ]}
        registry = {"service": [{"host": "unit-ops-01", "local_port": 18636}]}
        targets = inventory.pick_targets(hosts_cfg, registry, None)
        self.assertEqual(targets[0][1], "infra-ops-01")

    def test_reconcile_marks_unreachable_node(self):
        res = inventory.reconcile(
            [{"ok": False, "node": "unit-mac-09", "error": "ssh timeout"}], {"service": []})
        self.assertEqual(res["counts"].get("UNREACHABLE"), 1)
        self.assertEqual(res["nodes_scanned"], 0)
        self.assertEqual(res["nodes_total"], 1)

    def test_pick_targets_prioritizes_registry_hosts(self):
        """锁 bug②：注册表涉及的主机必须排前面，否则 --max-nodes 一截就 OK 恒为 0。"""
        hosts_cfg = {"host": [
            {"id": "home-pc-01", "access_name": "home-pc-01", "status": "active"},
            {"id": "home-pc-02", "access_name": "home-pc-02", "status": "active"},
            {"id": "unit-mac-03", "access_name": "unit-mac-03", "status": "active"},
        ]}
        registry = {"service": [{"host": "unit-mac-03", "local_port": 3000}]}
        targets = inventory.pick_targets(hosts_cfg, registry, None)
        # 契约(2026-12-11 起): 返回 [(ssh 目标, 规范 id, ssh 用户)] ⇒ 断言落在规范 id 上。
        self.assertEqual([t[1] for t in targets][0], "unit-mac-03",
                         "注册表涉及的主机必须排最前（否则 --max-nodes 会把它截掉）")
        self.assertEqual(sorted(t[1] for t in targets),
                         sorted(["home-pc-01", "home-pc-02", "unit-mac-03"]))

    def test_pick_targets_carries_the_ssh_user(self):
        """第三元组是 ssh_user(2026-12-11 改的)。

        为什么必须有: 不同节点用户不同(exec-host-01=root / unit-net-01=ops)⇒ 用裸目标
        会退回当前用户名 ⇒ Permission denied 被误判成「服务不可达」(假告警)。
        """
        hosts_cfg = {"host": [
            {"id": "exec-host-01", "access_name": "unit-ops-01", "status": "active",
             "tailnet_ip": "100.64.0.9", "ssh_user": "root"},
            {"id": "unit-net-01", "access_name": "unit-net-01", "status": "active",
             "tailnet_ip": "100.64.0.8", "ssh_user": "ops"},
        ]}
        targets = inventory.pick_targets(hosts_cfg, {"service": []}, None)
        self.assertEqual(targets, [("100.64.0.9", "exec-host-01", "root"),
                                   ("100.64.0.8", "unit-net-01", "ops")])

    def test_pick_targets_skips_unregistered_and_proposed(self):
        hosts_cfg = {"host": [
            {"id": "x-1", "access_name": "x-1", "status": "unregistered"},
            {"id": "x-2", "access_name": "x-2", "status": "proposed"},
            {"id": "x-3", "access_name": "x-3", "status": "active"},
        ]}
        targets = inventory.pick_targets(hosts_cfg, {"service": []}, None)
        self.assertEqual([t[1] for t in targets], ["x-3"], "未注册/仅提案的节点不扫")

    def test_pick_targets_skips_retired(self):
        """退役的机器不扫(2026-12-11 引入 host 级 retired)。

        裁决来源:创造者「embp2014 先不用管」⇒ 扫它只会持续产 UNREACHABLE 噪声,
        把真实缺口淹掉(噪声掩盖缺陷比缺陷本身更贵)。
        """
        hosts_cfg = {"host": [
            {"id": "x-1", "access_name": "x-1", "status": "retired"},
            {"id": "x-2", "access_name": "x-2", "status": "active"},
        ]}
        targets = inventory.pick_targets(hosts_cfg, {"service": []}, None)
        self.assertEqual([t[1] for t in targets], ["x-2"], "已退役的节点不进服务扫描面")


class TaskInventoryTests(unittest.TestCase):
    """任务对账的判定口径：停滞只对「预期每 300s 跑一次」的 cycle step 判。"""

    NOW = 1_700_000_000.0

    def _row(self, jobs):
        return {r["job"]: r for r in tasks.analyze(jobs, self.NOW)["rows"]}

    def test_cycle_step_too_old_is_stalled(self):
        old = self.NOW - 5000
        rows = self._row([{"job": "collect", "status": "ok", "ts": old}])
        self.assertEqual(rows["collect"]["status"], "STALLED")

    def test_occasional_job_not_stalled(self):
        """偶发/手动任务（如 logrotate）长期没跑是正常的 ⇒ 不许判 STALLED（作者实测修过的误报）。"""
        old = self.NOW - 100000  # 早于 2 小时窗口 ⇒ 窗口内无执行
        rows = self._row([{"job": "logrotate", "status": "ok", "ts": old}])
        self.assertEqual(rows["logrotate"]["status"], "IDLE")
        self.assertNotEqual(rows["logrotate"]["status"], "STALLED")

    def test_last_run_failed_is_failing(self):
        jobs = [{"job": "collect", "status": "ok", "ts": self.NOW - 60},
                {"job": "collect", "status": "fail", "ts": self.NOW - 10}]
        rows = self._row(jobs)
        self.assertEqual(rows["collect"]["status"], "FAILING",
                         "最后一次就失败 = 现在就是坏的 ⇒ 必须 FAILING")

    def test_flaky_but_last_ok_is_degraded(self):
        jobs = ([{"job": "collect", "status": "fail", "ts": self.NOW - 100 - i} for i in range(6)]
                + [{"job": "collect", "status": "ok", "ts": self.NOW - 10}])
        rows = self._row(jobs)
        self.assertEqual(rows["collect"]["status"], "DEGRADED")

    def test_old_failures_do_not_poison_current_health(self):
        """窗口外的老失败不许拉高当下失败率（否则历史故障会长期把任务说成坏的）。"""
        jobs = ([{"job": "collect", "status": "fail", "ts": self.NOW - 100000 - i} for i in range(50)]
                + [{"job": "collect", "status": "ok", "ts": self.NOW - 10}])
        rows = self._row(jobs)
        self.assertEqual(rows["collect"]["status"], "OK")
        self.assertEqual(rows["collect"]["runs"], 1, "失败率样本只取最近窗口")

    def test_norm_ts_accepts_common_fields(self):
        self.assertEqual(tasks.norm_ts({"ts": 12.5}), 12.5)
        self.assertEqual(tasks.norm_ts({"time": "13.5"}), 13.5)
        self.assertIsNone(tasks.norm_ts({"ts": "not-a-number"}))
        self.assertIsNone(tasks.norm_ts({}))


class ServiceCoverageTests(unittest.TestCase):
    """注册表覆盖对账的分类口径（只判定，不写配置）。"""

    REG = {("unit-mac-03", 3000): "serve"}

    def test_classify_registered(self):
        cat, why = coverage.classify({"host": "unit-mac-03", "port": 3000, "status": "active"}, self.REG)
        self.assertEqual(cat, "registered")
        self.assertIn("serve", why)

    def test_classify_native_unregistered_is_real_gap(self):
        cat, _ = coverage.classify(
            {"host": "unit-mac-03", "port": 1234, "status": "active", "bind": "100.93.88.38"}, self.REG)
        self.assertEqual(cat, "native_unregistered")

    def test_classify_loopback_and_wildcard_need_human(self):
        cat, _ = coverage.classify(
            {"host": "h", "port": 1, "status": "active", "bind": "127.0.0.1"}, self.REG)
        self.assertEqual(cat, "loopback_unregistered")
        cat, _ = coverage.classify(
            {"host": "h", "port": 2, "status": "active", "bind": "0.0.0.0"}, self.REG)
        self.assertEqual(cat, "wildcard_unregistered")
        cat, _ = coverage.classify({"host": "h", "port": 3, "status": "active"}, self.REG)
        self.assertEqual(cat, "wildcard_unregistered", "没声明 bind 也按监听所有地址处理")

    def test_inactive_is_not_counted(self):
        cat, why = coverage.classify(
            {"host": "h", "port": 1, "status": "stopped", "bind": "100.1.2.3"}, self.REG)
        self.assertEqual(cat, "inactive")
        self.assertIn("active", why)


if __name__ == "__main__":
    unittest.main()