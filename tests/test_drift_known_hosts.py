"""漂移检查: 清单接入方式改了但 known_hosts 没跟上 ⇒ 采集塌一块。"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import drift_check


def host(**kw):
    base = {"id": "bot-02", "zone": "lab", "os": "linux", "status": "active",
            "reach": "tailnet", "tailnet_ip": "100.82.35.75",
            "ssh_alias": "bot-02", "ssh_user": "root"}
    base.update(kw)
    return base


class KnownHostsGapTest(unittest.TestCase):
    def test_missing_key_is_reported(self):
        gaps = drift_check.known_hosts_gaps([host()], key_lookup=lambda t: False)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["kind"], "known-hosts")
        self.assertEqual(gaps[0]["key"], "bot-02")
        self.assertEqual(gaps[0]["severity"], "warn")
        self.assertIn("100.82.35.75", gaps[0]["msg"])

    def test_pinned_key_is_not_reported(self):
        gaps = drift_check.known_hosts_gaps([host()], key_lookup=lambda t: True)
        self.assertEqual(gaps, [])

    def test_lan_hosts_check_lan_ip(self):
        h = host(id="nas-01", reach="lan", lan_ip="192.168.31.180", tailnet_ip=None)
        seen = []

        def lookup(target):
            seen.append(target)
            return False

        gaps = drift_check.known_hosts_gaps([h], key_lookup=lookup)
        self.assertEqual(seen, ["192.168.31.180"])
        self.assertEqual(len(gaps), 1)

    def test_skipped_categories_are_ignored(self):
        """与生成器规则一致: unregistered/proposed/windows/alias 不生成 SSH 入口。"""
        skipped = [
            host(id="a", status="unregistered"),
            host(id="b", status="proposed"),
            host(id="c", os="windows"),
            host(id="d", reach="alias"),
        ]
        gaps = drift_check.known_hosts_gaps(skipped, key_lookup=lambda t: False)
        self.assertEqual(gaps, [])

    def test_hosts_without_ssh_entry_need_no_host_key(self):
        """清单没声明 SSH 入口的机器按契约不采集, 不需要主机键。"""
        h = host(id="mbp-5-rex", ssh_alias=None, ssh_user=None)
        gaps = drift_check.known_hosts_gaps([h], key_lookup=lambda t: False)
        self.assertEqual(gaps, [])

    def test_local_machine_needs_no_host_key(self):
        """采集中枢采集自己时走本地 shell(不 SSH)⇒ 不该要求自己的主机键。

        回归：2026-12-04 hub(unit-mac-03)被自己的闸门报成 known-hosts 缺口，
        根因是闸门没排除"本机"——采集器对 h["id"] == me 走本地执行，从不 SSH 自己。
        """
        gaps = drift_check.known_hosts_gaps([host(id="unit-mac-03")],
                                          key_lookup=lambda t: False,
                                          local_id="unit-mac-03")
        self.assertEqual(gaps, [])
        # 其他机器照旧要主机键
        gaps = drift_check.known_hosts_gaps([host(id="bot-02")],
                                          key_lookup=lambda t: False,
                                          local_id="unit-mac-03")
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["key"], "bot-02")

    def test_collector_gate_follows_local_config(self):
        """known_hosts 闸门只在采集中枢上生效(非中枢节点不采集, 查了也是假缺口)。"""
        from fleetlib import local_config_dir
        cfg = local_config_dir()
        try:
            me = (cfg / "host").read_text().strip()
            hub = (cfg / "hub").read_text().strip()
        except OSError:
            self.skipTest("本机无 fleet-ops 本地配置")
        self.assertEqual(drift_check.is_collector(), bool(me) and me == hub)


if __name__ == "__main__":
    unittest.main()
