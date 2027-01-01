"""网络设施层解析器的离线合同。

护的是三类回归(都来自 2026-12-04 现场实测):
  1. 十六进制掩码解析失败 ⇒ 网段退化成裸 IP
  2. netstat 列数判断错误 ⇒ 默认路由整段丢失 ⇒ 网关判据失效
  3. macOS 省略 MAC 前导零 ⇒ 严格 6 段正则把大部分邻居判成非法

外加 2026-12-04 网络设施清单引入后的两类回归:
  4. 地址漂移 ⇒ 已登记机器被误报成"清单外待确认"(MAC 才是稳定身份)
  5. 清单登记但现场未见 ⇒ 设施"人间蒸发"(必须显式列离线, 不能悄悄消失)

样本全部取自采集中枢(unit-mac-03)的真实输出, 不是编造的。
"""
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

from hawkui import network
from hawkui.network import (
    _netmask_to_prefix, _normalize_mac, assign_segments, classify, default_gateways,
    facility_index, inventory_index, load_facilities, mac_index, offline_facilities,
    parse_arp, parse_ifconfig, parse_routes, segment_rows, site_segments,
)

IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether d0:11:e5:0c:e6:40
\tinet 192.168.77.203 netmask 0xffffff00 broadcast 192.168.77.255
\tstatus: active
en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 169.254.48.150 netmask 0xffff0000 broadcast 169.254.255.255
en1: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.177.101 netmask 0xffffff00 broadcast 192.168.177.255
utun6: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1500
\tinet 100.93.88.38 --> 100.93.88.38 netmask 0xffffffff
"""

ARP = """? (169.254.48.150) at 8e:5:42:dc:94:7e on en5 permanent [ethernet]
? (192.168.77.1) at ec:6c:9f:ee:c6:84 on en0 ifscope [ethernet]
? (192.168.77.2) at c8:a3:62:9:9d:ad on en0 ifscope [ethernet]
? (192.168.77.3) at (incomplete) on en0 ifscope [ethernet]
? (192.168.77.10) at 38:5:25:39:48:ea on en0 ifscope [ethernet]
? (192.168.77.21) at 3c:7:54:4c:b7:d1 on en0 ifscope [ethernet]
? (192.168.77.26) at 68:5b:35:bf:7:d9 on en0 ifscope [ethernet]
? (192.168.77.203) at d0:11:e5:c:e6:40 on en0 ifscope permanent [ethernet]
? (192.168.77.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]
? (192.168.177.1) at 5c:a0:2:cd:5c:1c on en1 ifscope [ethernet]
? (224.0.0.251) at 1:0:5e:0:0:fb on en0 ifscope permanent [ethernet]
"""

ROUTES = """Routing tables

Internet:
Destination        Gateway            Flags               Netif Expire
default            192.168.77.1       UGScg                 en0
default            192.168.177.1      UGScIg                en1
100.64/10          utun6              USc                 utun6
127                127.0.0.1          UCS                   lo0
169.254            link#7             UCS                   en0      !
169.254.48.150     8e:5:42:dc:94:7e   UHLSW                 lo0
"""


class NetworkParsers(unittest.TestCase):
    def test_hex_netmask_yields_prefix_length(self):
        """回归: 0xffffff00 必须解出 /24, 不能退化成裸 IP。"""
        self.assertEqual(_netmask_to_prefix("0xffffff00"), 24)
        self.assertEqual(_netmask_to_prefix("0xffff0000"), 16)
        self.assertEqual(_netmask_to_prefix("255.255.255.0"), 24)
        self.assertEqual(_netmask_to_prefix("0xff000000"), 8)
        self.assertIsNone(_netmask_to_prefix("bogus"))

    def test_ifconfig_decodes_segments(self):
        segs = parse_ifconfig(IFCONFIG)
        by_iface = {s["iface"]: s for s in segs}
        self.assertEqual(by_iface["en0"]["cidr"], "192.168.77.203/24")
        self.assertEqual(by_iface["en1"]["cidr"], "192.168.177.101/24")

    def test_routes_recover_default_gateways(self):
        """回归: "default ... en0" 只有 4 列, 旧实现要求 >=5 列 ⇒ 网关全丢。"""
        routes = parse_routes(ROUTES)
        gws = default_gateways(routes)
        self.assertEqual([g["ip"] for g in gws], ["192.168.77.1", "192.168.177.1"])
        self.assertEqual([g["iface"] for g in gws], ["en0", "en1"])

    def test_arp_accepts_shortened_octets(self):
        """回归: macOS 把 c8:a3:62:09:9d:ad 打成 c8:a3:62:9:9d:ad, 须补零后接受。"""
        rows = parse_arp(ARP)
        by_ip = {r["ip"]: r for r in rows}
        self.assertEqual(by_ip["192.168.77.2"]["mac"], "c8:a3:62:09:9d:ad")
        self.assertEqual(by_ip["192.168.77.26"]["mac"], "68:5b:35:bf:07:d9")
        self.assertEqual(by_ip["192.168.177.1"]["mac"], "5c:a0:02:cd:5c:1c")

    def test_arp_drops_broadcast_multicast_incomplete_and_linklocal(self):
        ips = {r["ip"] for r in parse_arp(ARP)}
        self.assertNotIn("192.168.77.3", ips)      # (incomplete)
        self.assertNotIn("192.168.77.255", ips)    # 广播
        self.assertNotIn("224.0.0.251", ips)       # 组播
        self.assertNotIn("169.254.48.150", ips)    # 链路本地
        self.assertIn("192.168.77.203", ips)       # 本机

    def test_normalize_mac_rejects_broadcast_and_multicast(self):
        self.assertIsNone(_normalize_mac("ff:ff:ff:ff:ff:ff"))
        self.assertIsNone(_normalize_mac("1:0:5e:0:0:fb"))
        self.assertIsNone(_normalize_mac("aa:bb:cc:dd:ee"))
        self.assertEqual(_normalize_mac("d0:11:e5:c:e6:40"), "d0:11:e5:0c:e6:40")

    def test_site_segments_exclude_loopback_linklocal_and_tunnel(self):
        segs = site_segments(parse_ifconfig(IFCONFIG), default_gateways(parse_routes(ROUTES)))
        ifaces = {s["iface"] for s in segs}
        self.assertEqual(ifaces, {"en0", "en1"})

    def test_classify_cross_checks_inventory(self):
        segs = site_segments(parse_ifconfig(IFCONFIG), default_gateways(parse_routes(ROUTES)))
        gws = default_gateways(parse_routes(ROUTES))
        neighbors = parse_arp(ARP)
        inventory = {"unit-bot-01": {"lan_ip": "192.168.77.21",
                                    "display_name": "单位机器人 01",
                                    "access_name": "unit-bot-01"}}
        devices = classify(segs, neighbors, gws, inventory)
        by_ip = {d["ip"]: d for d in devices}
        self.assertEqual(by_ip["192.168.77.1"]["kind"], "gateway")
        self.assertEqual(by_ip["192.168.77.203"]["kind"], "self")
        self.assertEqual(by_ip["192.168.77.21"]["kind"], "host")
        self.assertEqual(by_ip["192.168.77.21"]["host_id"], "unit-bot-01")
        self.assertEqual(by_ip["192.168.77.2"]["kind"], "unregistered")
        self.assertEqual(by_ip["192.168.77.10"]["kind"], "unregistered")

    def test_inventory_index_covers_lan_ip_and_lan_ips(self):
        idx = inventory_index({"h1": {"lan_ip": "1.2.3.4", "lan_ips": ["5.6.7.8"],
                                      "display_name": "机器一", "access_name": "a-01"},
                               "h2": {"tailnet_ip": "9.9.9.9"}})
        self.assertEqual(idx["1.2.3.4"]["id"], "h1")
        self.assertEqual(idx["5.6.7.8"]["access_name"], "a-01")
        self.assertEqual(idx["9.9.9.9"]["id"], "h2")

    def test_segment_rows_count_by_kind(self):
        segs = site_segments(parse_ifconfig(IFCONFIG), default_gateways(parse_routes(ROUTES)))
        gws = default_gateways(parse_routes(ROUTES))
        neighbors = parse_arp(ARP)
        from hawkui.network import assign_segments
        devices = assign_segments(classify(segs, neighbors, gws, {}), segs)
        rows = {r["iface"]: r for r in segment_rows(devices, segs, gws)}
        self.assertEqual(rows["en0"]["gateway"], "192.168.77.1")
        self.assertEqual(rows["en1"]["gateway"], "192.168.177.1")
        self.assertEqual(rows["en0"]["hosts"], 1)          # 只有 .203 是本机
        # .1 算网关、.203 算本机, 剩下 .2 .10 .21 .26 是清单外待确认
        self.assertEqual(rows["en0"]["unregistered"], 4)
        self.assertEqual(rows["en1"]["neighbors"], 1)      # .177.1


# ── 网络设施清单(2026-12-04 现场核认后引入) ──────────────────────────────
FACILITIES = [
    {"id": "unit-router-01", "access_name": "unit-router-01", "kind": "router",
     "display_name": "单位主路由", "lan_ips": ["192.168.77.1"],
     "macs": ["ec:6c:9f:ee:c6:84"], "model": ""},
    {"id": "unit-switch-01", "access_name": "unit-switch-01", "kind": "switch",
     "display_name": "单位网管交换机 · Tenda TEG2208D(8 口)", "lan_ips": ["192.168.77.201"],
     "macs": ["0c:85:09:8c:c0:aa"], "model": "TEG2208D"},
    {"id": "unit-mifi-01", "access_name": "unit-mifi-01", "kind": "mifi",
     "display_name": "随身 WiFi(177 段网关)", "lan_ips": ["192.168.177.1"],
     "macs": ["5c:a0:02:cd:5c:1c"], "model": ""},
]


def _scene():
    segs = site_segments(parse_ifconfig(IFCONFIG), default_gateways(parse_routes(ROUTES)))
    gws = default_gateways(parse_routes(ROUTES))
    return segs, gws, parse_arp(ARP)


class FetchNetworkTests(unittest.IsolatedAsyncioTestCase):
    async def test_unseen_facility_is_counted_in_its_segment(self):
        bundle = f"{IFCONFIG}\n###ARP###\n{ARP}\n###ROUTES###\n{ROUTES}"
        with (
            patch.object(network, "_cache", {"at": 0, "data": None}),
            patch.object(network, "_sweep", {"at": 0}),
            patch.object(network, "_candidates", set()),
            patch.object(network, "_ssh_run", side_effect=[bundle, "", ""]),
        ):
            result = await network.fetch_network("unit-mac-03", {}, facilities=FACILITIES)

        switch = next(d for d in result["devices"] if d["facility_id"] == "unit-switch-01")
        office_lan = next(row for row in result["segments"] if row["iface"] == "en0")
        self.assertEqual(switch["kind"], "facility_offline")
        self.assertEqual(switch["segment"], office_lan["cidr"])
        self.assertEqual(office_lan["neighbors"], 6)
        self.assertEqual(office_lan["facilities"], 2)
        self.assertEqual(office_lan["facilities_offline"], 1)

    def test_invalid_registered_address_is_ignored(self):
        segments, _, _ = _scene()
        entry = dict(FACILITIES[1], lan_ips=["invalid", "192.168.77.201"])
        self.assertEqual(
            [d["ip"] for d in offline_facilities([entry], [], segments)],
            ["192.168.77.201"],
        )


class FacilityCrossCheck(unittest.TestCase):
    def test_registered_facility_wins_over_generic_gateway_label(self):
        """已登记设施 ⇒ kind=facility(带设施类型), 不是"默认网关"这种泛标签。"""
        segs, gws, neighbors = _scene()
        devices = classify(segs, neighbors, gws, {}, facilities=FACILITIES)
        by_ip = {d["ip"]: d for d in devices}
        router = by_ip["192.168.77.1"]
        self.assertEqual(router["kind"], "facility")
        self.assertEqual(router["facility_id"], "unit-router-01")
        self.assertEqual(router["facility_kind"], "router")
        self.assertEqual(router["display_name"], "单位主路由")
        # 177 段网关是随身 WiFi, 同样按设施登记
        self.assertEqual(by_ip["192.168.177.1"]["facility_kind"], "mifi")
        # 未登记的邻居仍归"待确认", 不被设施层吞掉
        self.assertEqual(by_ip["192.168.77.2"]["kind"], "unregistered")

    def test_registered_facility_not_on_wire_is_reported_offline(self):
        """回归: 清单登记、现场没看见 ⇒ 必须显式列出"现场未见", 不能悄悄消失。"""
        segs, gws, neighbors = _scene()
        devices = classify(segs, neighbors, gws, {}, facilities=FACILITIES)
        # 现场没有 .201(交换机), 也没有 .177.1 这条? 本样本 ARP 里 .177.1 在 ⇒ 只有 .201 离线
        offline = offline_facilities(FACILITIES, devices, segs)
        by_ip = {d["ip"]: d for d in offline}
        self.assertIn("192.168.77.201", by_ip)
        row = by_ip["192.168.77.201"]
        self.assertEqual(row["kind"], "facility_offline")
        self.assertEqual(row["facility_id"], "unit-switch-01")
        self.assertEqual(row["facility_kind"], "switch")
        self.assertEqual(row["display_name"], "单位网管交换机 · Tenda TEG2208D(8 口)")
        self.assertFalse(row["alive"])
        self.assertEqual(row["admin_ports"], [])
        # 离线设施仍要落回它所属网段, 否则网段视图里它就没了位置
        self.assertEqual(row["segment"], "192.168.77.203/24")
        # 现场看见的设施不该再被重复列为离线
        self.assertNotIn("192.168.77.1", by_ip)
        self.assertNotIn("192.168.177.1", by_ip)

    def test_machine_identified_by_mac_when_address_drifted(self):
        """回归: DHCP 换地址后, 同一台已登记机器不得被报成"清单外待确认"。

        现场 MAC(c8:a3:62:09:9d:ad) 与清单 wol_mac 逐字节吻合 ⇒ 还是它, 只是地址变了。
        """
        segs, gws, neighbors = _scene()
        inventory = {"unit-bot-09": {"wol_mac": "c8:a3:62:09:9d:ad",
                                    "lan_ip": "192.168.77.99",   # 旧址, 已漂
                                    "display_name": "单位机器人 09",
                                    "access_name": "unit-bot-09"}}
        devices = classify(segs, neighbors, gws, inventory)
        by_ip = {d["ip"]: d for d in devices}
        drifted = by_ip["192.168.77.2"]
        self.assertEqual(drifted["kind"], "host")
        self.assertEqual(drifted["host_id"], "unit-bot-09")
        self.assertEqual(drifted["display_name"], "单位机器人 09")
        # MAC 不匹配的邻居仍然是待确认
        self.assertEqual(by_ip["192.168.77.10"]["kind"], "unregistered")

    def test_mac_index_only_accepts_real_macs(self):
        idx = mac_index({"h1": {"wol_mac": "AA:BB:CC:DD:EE:FF", "display_name": "机器一"},
                         "h2": {"wol_mac": "  ", "display_name": "机器二"},
                         "h3": {"display_name": "机器三"}})
        self.assertEqual(idx["aa:bb:cc:dd:ee:ff"]["id"], "h1")
        self.assertEqual(len(idx), 1)

    def test_facility_index_and_segment_counts(self):
        idx = facility_index(FACILITIES)
        self.assertEqual(idx["192.168.77.201"]["id"], "unit-switch-01")
        self.assertEqual(idx["192.168.177.1"]["kind"], "mifi")
        segs, gws, neighbors = _scene()
        devices = assign_segments(classify(segs, neighbors, gws, {}, facilities=FACILITIES), segs)
        devices += offline_facilities(FACILITIES, devices, segs)
        rows = {r["iface"]: r for r in segment_rows(devices, segs, gws)}
        self.assertEqual(rows["en0"]["facilities"], 2)          # .77.1 在场 + .201 未现身
        self.assertEqual(rows["en0"]["facilities_offline"], 1)
        self.assertEqual(rows["en1"]["facilities"], 1)          # 177.1 在场
        self.assertEqual(rows["en1"]["facilities_offline"], 0)

    def test_load_facilities_reads_table_and_survives_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hosts.toml"
            p.write_text(
                "[[facility]]\nid = \"unit-switch-01\"\nkind = \"switch\"\n"
                "display_name = \"单位网管交换机\"\nlan_ips = [\"192.168.77.201\"]\n"
                "\n[[host]]\nid = \"bot-01\"\n")
            rows = load_facilities(p)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["kind"], "switch")
            self.assertEqual(rows[0]["lan_ips"], ["192.168.77.201"])
            # 清单里没有 [[facility]] 表 ⇒ 空表, 不是报错
            self.assertEqual(load_facilities(Path(tmp) / "missing.toml"), [])


if __name__ == "__main__":
    unittest.main()


class CachedLayerContract(unittest.TestCase):
    def test_unavailable_fallback_advertises_ttl_for_client_expiry(self):
        """客户端要按自身 ttl 判断现场层是否过期, 降级兜底也必须带 ttl_seconds。"""
        with patch.object(network, "_cache", {}):
            layer = network.cached_layer("unit-mac-03")
        self.assertEqual(layer["state"], "UNAVAILABLE")
        self.assertEqual(layer["ttl_seconds"], network.CACHE_TTL_SECONDS)
