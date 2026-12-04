"""面板直读探针( hawkui/direct.py )的离线合同。

护的是这几条:
  1. 只认白名单里的键 —— 直读不是"什么键都往面板塞"的通道;
  2. 片段取自 probes.d/ —— 采样口径与采集器同源(不是另写一份);
  3. 目标筛选要有界: 没有 SSH 入口 / 不该采的机器 / 已判 down 的机器都不去碰;
  4. 只用 fleet ssh 配置里的别名(云端 VPS 别名只在家机 ~/.ssh/config 里,
     用 -F fleet 配置会把它们全变成"解析不了")。
"""
import unittest
from unittest import mock

from hawkui import direct

INVENTORY = {
    "bot-01": {"os": "linux", "status": "active", "access_name": "unit-bot-01"},
    "studio-01": {"os": "macos", "status": "active", "access_name": "studio-01"},
    "nas-01": {"os": "linux", "status": "optional", "access_name": "home-nas-01"},
    "gone": {"os": "linux", "status": "optional", "access_name": "unit-bot-08"},
    "vps-01": {"os": "linux", "status": "active", "access_name": "tencent-sv"},
    "no-ssh": {"os": "linux", "status": "active"},
    "windows-01": {"os": "windows", "status": "active", "access_name": "unit-bot-07"},
    "unregistered": {"os": "linux", "status": "unregistered", "access_name": "unit-bot-06"},
}


class ParseProbe(unittest.TestCase):
    def test_keeps_only_whitelisted_keys(self):
        text = ("temp_c=42\nfan_rpm=1800\ntherm_pressure=1\nos=Linux\nload1=0.5\n"
                "vol_MODEL_used_pct=55\nvol_mounts=MODEL:55\nsshbrute_today=3\n")
        out = direct.parse_probe(text)
        self.assertEqual(out["temp_c"], 42)
        self.assertEqual(out["fan_rpm"], 1800)
        self.assertEqual(out["therm_pressure"], 1)
        self.assertEqual(out["vol_MODEL_used_pct"], 55.0)
        self.assertEqual(out["vol_mounts"], "MODEL:55")
        self.assertNotIn("os", out)
        self.assertNotIn("load1", out)
        self.assertNotIn("sshbrute_today", out)

    def test_ignores_garbage_values(self):
        out = direct.parse_probe("temp_c=abc\nfan_rpm=\nvol_MODEL_used_pct=x\n")
        self.assertEqual(out, {})

    def test_empty_text(self):
        self.assertEqual(direct.parse_probe(""), {})
        self.assertEqual(direct.parse_probe(None), {})


class ProbeScript(unittest.TestCase):
    def test_script_comes_from_probes_d(self):
        script = direct.probe_script()
        self.assertIn("probes.d/hw_sensors.sh", script)
        self.assertIn("probes.d/vol_usage.sh", script)
        self.assertNotIn("probes.d/_template.sh", script)


class SelectTargets(unittest.TestCase):
    def test_filters_by_os_status_and_ssh_entry(self):
        with mock.patch.object(direct, "fleet_aliases", return_value={
                "unit-bot-01", "studio-01", "home-nas-01", "unit-bot-08", "unit-bot-06"}):
            targets = direct.select_targets(INVENTORY)
        ids = [hid for hid, _alias in targets]
        self.assertIn("bot-01", ids)
        self.assertIn("studio-01", ids)
        self.assertNotIn("vps-01", ids)        # 别名不在 fleet 配置里(云端 VPS 在家机配置)
        self.assertNotIn("no-ssh", ids)        # 没有 SSH 入口
        self.assertNotIn("windows-01", ids)    # 不是 linux/macos
        self.assertNotIn("unregistered", ids)  # 清单里是未登记

    def test_skips_hosts_already_judged_down(self):
        hosts = {"bot-01": {"state": "down"}}
        with mock.patch.object(direct, "fleet_aliases", return_value={"unit-bot-01"}):
            targets = direct.select_targets(INVENTORY, hosts)
        self.assertEqual(targets, [])

    def test_respects_max_targets(self):
        big = {f"h{i}": {"os": "linux", "status": "active", "access_name": "a"} for i in range(80)}
        with mock.patch.object(direct, "fleet_aliases", return_value={"a"}):
            targets = direct.select_targets(big)
        self.assertLessEqual(len(targets), direct.MAX_TARGETS)


class AliasCandidates(unittest.TestCase):
    """SSH 入口候选: 首选 access_name, 再 lan_alias(同网段直连)兜底。

    背景: 单位网的 tailnet 控制面依赖 um870, 它一关机单位几台 Mac 就掉出
    tailnet ⇒ 直读整批丢数据。清单登记的 lan_alias 是同网段的直连入口。
    """

    def test_orders_access_name_first_then_lan_alias(self):
        inv = {"access_name": "unit-mac-02", "ssh_alias": "unit-studio",
               "lan_alias": "unit-studio-lan"}
        self.assertEqual(direct.alias_candidates(inv),
                         ("unit-mac-02", "unit-studio", "unit-studio-lan"))

    def test_accepts_lan_alias_list(self):
        inv = {"access_name": "unit-hv-04", "lan_alias": ["unit-hv-04-lan", "285h-02-lan"]}
        self.assertEqual(direct.alias_candidates(inv),
                         ("unit-hv-04", "unit-hv-04-lan", "285h-02-lan"))

    def test_drops_duplicates_and_blanks(self):
        inv = {"access_name": "bot-01", "ssh_alias": "bot-01", "lan_alias": ""}
        self.assertEqual(direct.alias_candidates(inv), ("bot-01",))

    def test_target_keeps_only_known_aliases(self):
        inv = {"os": "macos", "status": "active", "access_name": "unit-mac-02",
               "lan_alias": "unit-studio-lan"}
        with mock.patch.object(direct, "fleet_aliases",
                               return_value={"unit-mac-02", "unit-studio-lan"}):
            targets = direct.select_targets({"h1": inv})
        self.assertEqual(targets, [("h1", ("unit-mac-02", "unit-studio-lan"))])


class FleetAliases(unittest.TestCase):
    def test_parses_host_lines(self):
        text = "Host control-01 mini mini-ts\n    HostName 100.64.110.118\nHost bot-01 unit-bot-01\n"
        with mock.patch("pathlib.Path.read_text", return_value=text):
            aliases = direct.fleet_aliases()
        self.assertIn("bot-01", aliases)
        self.assertIn("control-01", aliases)
        self.assertNotIn("HostName", aliases)


if __name__ == "__main__":
    unittest.main()
