"""清单同步 preflight 门禁(2026-12-10, 台账 §0.42):「清单先行、代码未到」的可判定版本。

事故(台账 §0.36): 清单同步把 7 台云区 VPS 的 reach 由 alias 改成 tailnet ⇒ ⇒
采集器的固定观察者路径**直接拒收**它们 ⇒ ⇒ 7 台同时 noaccess(up 29→22)⇒ ⇒
域级键反而喊「网段断电/出口故障」⇒ ⇒ 喊错方向。

本工具把「清单」与「目标机采集器」的契约对齐**前置**到同步之前:
  · **阻断**(退出码 1): 同步过去 ⇒ ⇒ 采集器**必然采不到** ⇒ ⇒ 必须先改清单。
  · **提示**(退出码仍是 0): 已经坏着、但同步不会让它更坏 ⇒ ⇒ 只报, 不拦。
  · **不可判**(退出码 2): 判据读不到 ⇒ ⇒ 交人工, 既不放行也不当拒绝。

⚠ 最关键的一条用例是**一致性守卫**: 本工具为了能检查「目标机上那个版本的」采集器,
  必须**独立编码**观察者契约(不能 import 目标机的代码)⇒ ⇒ 独立编码会漂 ⇒ ⇒
  ⇒ ⇒ 守卫用例直接拿仓库里的 collect.py 当靶子, 逐字段比对两边 ⇒ ⇒ 漂了就 CI 红。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import collect  # noqa: E402
import inventory_sync_preflight as pf  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
COLLECTOR = REPO / "tools" / "collect.py"


def good_host(hid="tencent-sv"):
    return {"id": hid, "zone": "cloud", "role": "vps", "os": "linux",
            "status": "active", "reach": "alias", "ssh_alias": hid}


class ObserverTableExtraction(unittest.TestCase):
    def test_extracts_from_real_collector(self):
        table = pf.observer_targets(COLLECTOR)
        self.assertIn("tencent-sv", table)
        self.assertEqual(len(table["tencent-sv"]), 3)

    def test_missing_table_is_undecidable(self):
        """目标采集器里没有观察者表 ⇒ ⇒ 不可判 ⇒ ⇒ 绝不当作「没有观察者路径」。"""
        with self.assertRaises(pf.Undecidable):
            pf.observer_targets(Path("/nonexistent/collect.py"))

    def test_collector_without_table_is_undecidable(self):
        """并发会话的新 collect.py(496 行)里没有这张表 ⇒ ⇒ 同样不可判。"""
        with self.assertRaises(pf.Undecidable):
            pf.observer_targets(Path(__file__).with_name("no_such_collector.py"))


class BlockingRules(unittest.TestCase):
    def setUp(self):
        self.targets = pf.observer_targets(COLLECTOR)

    def test_contract_mismatch_blocks(self):
        host = good_host()
        host["reach"] = "tailnet"
        blocking, _ = pf.preflight([host], self.targets)
        self.assertEqual([b["kind"] for b in blocking], ["vps-contract"])
        self.assertIn("reach", blocking[0]["msg"])

    def test_unknown_reach_blocks(self):
        """采集器与生成器都不认的 reach 取值 ⇒ ⇒ 阻断(生成器会把非 alias/tailnet 一律当 lan)。"""
        host = good_host()
        host["reach"] = "tailnett"
        blocking, _ = pf.preflight([host], self.targets)
        self.assertIn("reach-enum", [b["kind"] for b in blocking])

    def test_good_host_passes(self):
        blocking, _ = pf.preflight([good_host()], self.targets)
        self.assertEqual(blocking, [])

    def test_dead_entry_is_advisory_not_blocking(self):
        """观察者表里有、清单里没有 ⇒ ⇒ 提示级(冷备留档不算缺陷)⇒ ⇒ 不阻断。"""
        blocking, advisory = pf.preflight([good_host("tencent-sv")], self.targets)
        self.assertEqual(blocking, [])
        self.assertIn("observer-dead-entry", [a["kind"] for a in advisory])

    def test_cloud_vps_not_in_table_is_advisory(self):
        """zone=cloud/role=vps 但不在观察者表 ⇒ ⇒ 提示级(实测 bwg2 的形状)⇒ ⇒ 不阻断。

        ⚠ bwg2 已于 2026-12-10 补进观察者表(台账 §0.43)⇒ ⇒ 这里改用一台**不在表里**的
        合成主机来覆盖这条判据 ⇒ ⇒ 否则这条用例会因为 bwg2 被补表而失去意义。
        """
        host = good_host("zzz-cloud-vps-not-in-table")
        blocking, advisory = pf.preflight([host], self.targets)
        self.assertEqual(blocking, [])
        self.assertIn("vps-not-in-table", [a["kind"] for a in advisory])

    def test_bwg2_is_in_the_observer_table(self):
        """bwg2 补表后: 它必须在表里, 且清单字段与契约相符 ⇒ ⇒ preflight 放行。"""
        table = pf.observer_targets(COLLECTOR)
        self.assertIn("bwg2", table)
        hosts = pf.load_hosts(REPO / "inventory" / "hosts.toml")
        blocking, _ = pf.preflight(hosts, table)
        self.assertEqual([b for b in blocking if b["kind"] == "vps-contract"], [])

    def test_missing_id_blocks(self):
        blocking, _ = pf.preflight([{"zone": "cloud", "role": "vps"}], self.targets)
        self.assertIn("no-id", [b["kind"] for b in blocking])


class ContractConsistencyGuard(unittest.TestCase):
    """⚠ 最关键: 本工具**独立编码**的契约必须与 collect.py 的真实判据一致。

    ⇒ ⇒ 两者漂了就 CI 红 ⇒ ⇒ 防止「独立编码」变成「各说各话」。
    """

    def setUp(self):
        self.targets = pf.observer_targets(COLLECTOR)

    def _collector_rejects(self, host) -> bool:
        """collect.py 的 load_vps_observer 是否因**契约**不合约而拒收。"""
        try:
            collect.load_vps_observer(Path("/nonexistent/profile.json"), host)
        except ValueError as exc:
            return "与观察配置不符" in str(exc)
        except Exception:
            return False
        return False

    def test_field_by_field_agreement(self):
        cases = {
            "zone": "lab",
            "role": "node",
            "os": "darwin",
            "reach": "tailnet",
            "ssh_alias": "cloud-vps-01",
            "status": "planned",
        }
        for field, bad_value in cases.items():
            host = good_host()
            host[field] = bad_value
            self.assertTrue(self._collector_rejects(host), f"collect.py 应拒绝 {field}={bad_value}")
            blocking, _ = pf.preflight([host], self.targets)
            self.assertTrue(
                any(b["kind"] == "vps-contract" for b in blocking),
                f"preflight 应对 {field}={bad_value} 报阻断")

    def test_good_host_accepted_by_both(self):
        host = good_host()
        self.assertFalse(self._collector_rejects(host))
        blocking, _ = pf.preflight([host], self.targets)
        self.assertEqual(blocking, [])

    def test_lan_exception_agreement(self):
        """tencent-light-01 是 lan 例外 ⇒ ⇒ 两边都应当**不**因契约拒收它。"""
        address = self.targets["tencent-light-01"][0]
        host = {"id": "tencent-light-01", "zone": "cloud", "role": "vps", "os": "linux",
                "status": "active", "reach": "lan", "lan_ip": address,
                "ssh_alias": "tencent-light-01"}
        self.assertFalse(self._collector_rejects(host))
        blocking, _ = pf.preflight([host], self.targets)
        self.assertEqual(blocking, [])

    def test_lan_exception_wrong_address_blocks(self):
        """例外台的 lan_ip 必须等于观察表登记的地址 ⇒ ⇒ 写错也要拦。"""
        host = {"id": "tencent-light-01", "zone": "cloud", "role": "vps", "os": "linux",
                "status": "active", "reach": "lan", "lan_ip": "1.2.3.4",
                "ssh_alias": "tencent-light-01"}
        blocking, _ = pf.preflight([host], self.targets)
        self.assertTrue(any(b["kind"] == "vps-contract" for b in blocking))


class RepoInventory(unittest.TestCase):
    """本仓当前清单必须过得了自己的门禁(否则 CI 每次都红 ⇒ ⇒ 没人会看)。"""

    def test_repo_inventory_has_no_blocking_item(self):
        hosts = pf.load_hosts(REPO / "inventory" / "hosts.toml")
        blocking, advisory = pf.preflight(hosts, pf.observer_targets(COLLECTOR))
        self.assertEqual(blocking, [], f"本仓清单不应有阻断项: {blocking}")
        # 已知的两条提示: tencent-light-01(冷备留档)与 bwg2(独立遗留项)
        kinds = {a["kind"] for a in advisory}
        self.assertTrue(kinds.issubset({"observer-dead-entry", "vps-not-in-table"}), kinds)


if __name__ == "__main__":
    unittest.main()
