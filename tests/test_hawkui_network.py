"""网络设施层解析器的离线合同。

护的是三类回归(都来自 2026-12-04 现场实测):
  1. 十六进制掩码解析失败 ⇒ 网段退化成裸 IP
  2. netstat 列数判断错误 ⇒ 默认路由整段丢失 ⇒ 网关判据失效
  3. macOS 省略 MAC 前导零 ⇒ 严格 6 段正则把大部分邻居判成非法

样本全部取自采集中枢(unit-mac-03)的真实输出, 不是编造的。
"""
import unittest

from hawkui.network import (
    _netmask_to_prefix, _normalize_mac, classify, default_gateways, inventory_index,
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


if __name__ == "__main__":
    unittest.main()
