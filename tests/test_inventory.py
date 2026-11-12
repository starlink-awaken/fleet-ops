import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import inventory_gen  # noqa: E402
from fleetlib import (  # noqa: E402
    endpoint_reach,
    load_endpoints,
    load_inventory,
    validate,
    validate_endpoints,
)


def host(**kw):
    base = dict(id="a-01", aliases=[], role="worker", tier="T2", zone="lab", os="linux",
                status="active", reach="lan", lan_ip="192.168.77.9")
    base.update(kw)
    return base


def endpoint(**kw):
    base = dict(id="ep-01", host="a-01", port=8000, service="omlx", transport="http",
                api="openai-v1", bind="192.168.77.9", status="active")
    base.update(kw)
    return base


class RealInventory(unittest.TestCase):
    def test_real_inventory_is_valid(self):
        self.assertEqual(validate(load_inventory()), [])

    def test_generated_files_are_in_sync(self):
        r = subprocess.run([sys.executable, str(Path(inventory_gen.__file__)), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_exactly_one_lab_gateway(self):
        gws = [h for h in load_inventory() if h["role"] == "lab-gw"]
        self.assertEqual(len(gws), 1)

    def test_no_ipv6_literals_in_inventory(self):
        text = (Path(inventory_gen.__file__).parent.parent / "inventory/hosts.toml").read_text()
        for line in text.splitlines():
            if line.lstrip().startswith("#") or line.startswith(("notes", "wol_mac")):
                continue
            self.assertNotRegex(line, r"\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){3,}\b", line)


class ValidationRules(unittest.TestCase):
    def test_duplicate_id(self):
        self.assertTrue(any("重复 id" in e for e in validate([host(), host()])))

    def test_alias_collision_between_hosts(self):
        errs = validate([host(id="a-01", aliases=["x"]), host(id="a-02", aliases=["x"])])
        self.assertTrue(any("名称冲突" in e for e in errs))

    def test_via_must_exist(self):
        errs = validate([host(reach="via", via="nope")])
        self.assertTrue(any("不存在" in e for e in errs))

    def test_no_multi_hop(self):
        gw = host(id="gw")
        mid = host(id="mid", reach="via", via="gw")
        leaf = host(id="leaf", reach="via", via="mid")
        self.assertTrue(any("多级" in e for e in validate([gw, mid, leaf])))

    def test_two_gateways_rejected(self):
        errs = validate([host(id="g1", role="lab-gw"), host(id="g2", role="lab-gw")])
        self.assertTrue(any("lab-gw" in e for e in errs))

    def test_tailnet_needs_address(self):
        errs = validate([host(reach="tailnet", zone="home")])
        self.assertTrue(any("tailnet" in e for e in errs))

    def test_ipv6_literal_rejected(self):
        errs = validate([host(note_ip="2001:db8::1")])
        self.assertTrue(any("IPv6" in e for e in errs))

    def test_bad_enum(self):
        self.assertTrue(validate([host(tier="T9")]))

    def test_lan_alias_needs_lan_ip(self):
        errs = validate([host(reach="tailnet", tailnet_ip="100.1.1.1", lan_alias="x-lan", lan_ip=None)])
        self.assertTrue(any("lan_alias" in e for e in errs))

    def test_lan_alias_list_form_also_needs_lan_ip(self):
        errs = validate([host(reach="tailnet", tailnet_ip="100.1.1.1",
                              lan_alias=["x-lan", "y-lan"], lan_ip=None)])
        self.assertTrue(any("lan_alias" in e for e in errs))

    def test_lan_alias_must_not_duplicate_own_alias(self):
        # 同一个名字出现在主块与 lan 块 ⇒ ssh 取先匹配的那个, 行为取决于清单顺序 ⇒ 判错。
        errs = validate([host(reach="tailnet", tailnet_ip="100.1.1.1",
                              aliases=["x-lan"], lan_alias=["x-lan"], lan_ip="192.168.77.9")])
        self.assertTrue(any("重复" in e for e in errs))

    def test_lan_alias_collision_between_hosts(self):
        errs = validate([host(id="a-01", lan_alias="x-lan"), host(id="a-02", lan_alias="x-lan")])
        self.assertTrue(any("名称冲突" in e for e in errs))


class EndpointLedger(unittest.TestCase):
    """端点台账: 端口的唯一登记处 —— 校验与投影都要拦住漂移。"""

    def test_real_endpoints_are_valid(self):
        self.assertEqual(validate_endpoints(load_inventory(), load_endpoints()), [])

    def test_bind_must_be_a_registered_address_of_that_host(self):
        # 端口搬了家的典型形态: 服务还在, 但绑在没人登记过的地址上。
        errs = validate_endpoints([host(tailnet_ip="100.1.1.1")],
                                  [endpoint(bind="100.9.9.9")])
        self.assertTrue(any("不是该机登记过的地址" in e for e in errs))

    def test_lan_ips_address_is_a_valid_bind(self):
        # 一台机器同网段有多块网卡地址(MBP 的 en0 + en10)⇒ lan_ips 里的地址同样有效。
        h = host(tailnet_ip="100.1.1.1", lan_ip="192.168.77.9", lan_ips=["192.168.77.2"])
        errs = validate_endpoints([h], [endpoint(bind="192.168.77.2")])
        self.assertEqual(errs, [])

    def test_lan_ips_does_not_loosen_other_addresses(self):
        # 加了 lan_ips 也不放宽: 没登记过的地址仍然判错。
        h = host(tailnet_ip="100.1.1.1", lan_ip="192.168.77.9", lan_ips=["192.168.77.2"])
        errs = validate_endpoints([h], [endpoint(bind="192.168.77.3")])
        self.assertTrue(any("不是该机登记过的地址" in e for e in errs))

    def test_bind_error_lists_all_candidate_addresses(self):
        # 报错信息要体现全部候选地址(含 lan_ips)⇒ 一眼看出该用哪个地址。
        h = host(tailnet_ip="100.1.1.1", lan_ip="192.168.77.9", lan_ips=["192.168.77.2"])
        errs = validate_endpoints([h], [endpoint(bind="10.0.0.1")])
        self.assertTrue(any("192.168.77.2" in e and "192.168.77.9" in e for e in errs))

    def test_duplicate_socket_rejected_for_lan_ips_bind(self):
        # lan_ips 放开了地址, 但同一 host 的同一 (bind, port) 仍然只能登记一次。
        h = host(lan_ip="192.168.77.9", lan_ips=["192.168.77.2"])
        errs = validate_endpoints([h], [endpoint(bind="192.168.77.2"),
                                        endpoint(id="ep-02", bind="192.168.77.2")])
        self.assertTrue(any("端点冲突" in e for e in errs))

    def test_measured_endpoints_are_registered(self):
        # 2026-11-08 实测补登的端点必须在台账里, 且绑定地址与实测一致。
        by_id = {e["id"]: e for e in load_endpoints()}
        expected = {
            "control-01-aetherforge": ("control-01", 4000, "100.64.110.118", "active"),
            "control-01-llm-gateway": ("control-01", 9290, "100.64.110.118", "active"),
            "control-01-omlx-embed": ("control-01", 18700, "*", "active"),
            "infer-01-magpie-bun": ("infer-01", 3437, "127.0.0.1", "active"),
            "infer-01-aetherforge": ("infer-01", 4000, "100.68.80.44", "active"),
            "infer-01-llm-gateway": ("infer-01", 9290, "100.68.80.44", "active"),
            "infer-01-preseed-http": ("infer-01", 8088, "192.168.77.2", "active"),
            "infer-01-omlx-tunnel-unit": ("infer-01", 18081, "127.0.0.1", "active"),
            "infer-01-lmlink-co": ("infer-01", 39855, "*", "active"),
            "exec-host-01-pve-web-ui": ("exec-host-01", 8006, "192.168.77.10", "active"),
            "compute-i9-01-lb-worker": ("compute-i9-01", 8080, "*", "active"),
            # ⚠ 2026-11-10 06:27 实测订正: code-server 只绑 tailnet 地址(不是全接口)
            #    ⇒ lsof 实测 node PID 78519 TCP 100.124.50.75:3000 LISTEN
            #    ⇒ ⚠ 同一台机的 3000 【端口在但 HTTP 0 字节】(A-D30 二次复现)⇒ 见端点 note
            "unit-studio-01-code-server": ("unit-studio-01", 3000, "100.124.50.75", "active"),
            "nas-web": ("nas", 80, "192.168.31.180", "planned"),
            "nas-admin-api": ("nas", 5000, "192.168.31.180", "planned"),
        }
        for eid, (hid, port, bind, status) in expected.items():
            self.assertIn(eid, by_id)
            ep = by_id[eid]
            self.assertEqual((ep["host"], ep["port"], ep["bind"], ep["status"]),
                             (hid, port, bind, status), eid)
            self.assertTrue(ep.get("note"), f"{eid} 缺 note(实测证据)")

    def test_new_machine_nas_is_registered(self):
        # nas: 2026-11-08 实测全 closed ⇒ 登记为在册但不可达; SSH 关 ⇒ 无 ssh_alias。
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertIn("nas", by_id)
        h = by_id["nas"]
        self.assertEqual(h["lan_ip"], "192.168.31.180")
        self.assertEqual(h["zone"], "home")
        self.assertEqual(h["status"], "active")
        self.assertNotIn("ssh_alias", h)

    def test_control_01_lan_ip_registered(self):
        # ⚠ 2026-11-11 硬件换代为 Mac mini M6/16G ⇒ DHCP 租约变更
        # ⇒ ⚠ 2026-11-12 21:3x 实测 en0 = 192.168.31.184（⚠ 台账已同步）
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertEqual(by_id["control-01"]["lan_ip"], "192.168.31.184")

    def test_infer_01_lan_ips_registered(self):
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertEqual(by_id["infer-01"]["lan_ip"], "192.168.77.100")
        self.assertEqual(by_id["infer-01"]["lan_ips"], ["192.168.77.2"])

    def test_unknown_host_rejected(self):
        errs = validate_endpoints([host()], [endpoint(host="ghost")])
        self.assertTrue(any("不在机器清单里" in e for e in errs))

    def test_duplicate_socket_rejected(self):
        errs = validate_endpoints([host()], [endpoint(), endpoint(id="ep-02")])
        self.assertTrue(any("端点冲突" in e for e in errs))

    def test_bad_port_rejected(self):
        errs = validate_endpoints([host()], [endpoint(port=70000)])
        self.assertTrue(any("port" in e for e in errs))

    def test_duplicate_endpoint_id_rejected(self):
        errs = validate_endpoints([host()], [endpoint(), endpoint(port=8001)])
        self.assertTrue(any("id 重复" in e for e in errs))

    def test_reach_is_derived_not_handwritten(self):
        h = host(tailnet_ip="100.1.1.1", lan_ip="192.168.77.9")
        self.assertEqual(endpoint_reach(endpoint(bind="127.0.0.1"), h), "local")
        self.assertEqual(endpoint_reach(endpoint(bind="100.1.1.1"), h), "tailnet")
        self.assertEqual(endpoint_reach(endpoint(bind="192.168.77.9"), h), "lan")
        self.assertEqual(endpoint_reach(endpoint(bind="*"), h), "any")

    def test_reach_of_a_lan_ips_bind_is_lan(self):
        # lan_ips 里的地址同样是该机登记过的同网段地址 ⇒ 可达面是 lan, 不是「未登记地址」。
        h = host(lan_ip="192.168.77.9", lan_ips=["192.168.77.2"])
        self.assertEqual(endpoint_reach(endpoint(bind="192.168.77.2"), h), "lan")

    def test_ports_projection_covers_every_endpoint(self):
        eps = load_endpoints()
        data = inventory_gen.ports_json(load_inventory(), eps)
        self.assertIn('"endpoints"', data)
        for ep in eps:
            self.assertIn(ep["id"], data)

    def test_omlxc_backends_projection_matches_endpoints(self):
        # omlxc 后端由端点台账生成 ⇒ 端口/kind 不会再各写一份。
        eps = load_endpoints()
        text = inventory_gen.omlxc_backends_toml(load_inventory(), eps)
        for ep in eps:
            if not ep.get("kind") or ep.get("status", "active") != "active":
                continue
            self.assertIn(f'id = "{ep["id"]}"', text)
            self.assertIn(f'kind = "{ep["kind"]}"', text)
            self.assertIn(f'{ep["bind"]}:{ep["port"]}', text)

    def test_generated_files_are_in_sync_including_endpoints(self):
        r = subprocess.run([sys.executable, str(Path(inventory_gen.__file__)), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class NodeProjection(unittest.TestCase):
    """nodes.json 投影: 别名要原样带出(别仓靠它把 mini/mbp 映射到机器 id)。"""

    def test_nodes_json_carries_aliases(self):
        data = json.loads(inventory_gen.nodes_json(load_inventory()))
        by_id = {n["id"]: n for n in data["nodes"]}
        self.assertIn("mini", by_id["control-01"]["aliases"])
        self.assertIn("mbp", by_id["infer-01"]["aliases"])
        self.assertIn("um870", by_id["exec-host-01"]["aliases"])

    def test_nodes_json_aliases_default_to_empty_list(self):
        h = host()
        h.pop("aliases", None)
        data = json.loads(inventory_gen.nodes_json([h]))
        self.assertEqual(data["nodes"][0]["aliases"], [])

    def test_nodes_json_node_count_unchanged(self):
        hosts = load_inventory()
        data = json.loads(inventory_gen.nodes_json(hosts))
        self.assertEqual(len(data["nodes"]), len(hosts))

    def test_ports_md_unaffected_by_aliases(self):
        # aliases 只进 nodes.json; 端点台账视图(PORTS.md)不应因此变形。
        hs = load_inventory()
        same = copy.deepcopy(hs)
        for h in same:
            h["aliases"] = list(h.get("aliases", [])) + ["probe-alias"]
        self.assertEqual(inventory_gen.ports_md(hs, load_endpoints()),
                         inventory_gen.ports_md(same, load_endpoints()))


class Rendering(unittest.TestCase):
    def test_lan_alias_gets_its_own_host_block(self):
        # lan_alias = 同网段直连的第二个入口: 必须单独出一个 Host 块指向 lan_ip;
        # 混进主块就会解析成 tailnet 地址, 这个入口就白登记了。
        cfg = inventory_gen.ssh_config(load_inventory())
        self.assertIn("Host studio-lan studio-home-lan\n    HostName 192.168.77.103", cfg)
        main_block = [ln for ln in cfg.splitlines() if ln.startswith("Host studio-01 ")][0]
        self.assertNotIn("studio-lan", main_block)

    def test_multiple_lan_aliases_share_one_block(self):
        # 一台机器同网段有多个入口(studio-lan / studio-home-lan)⇒ 合成一个 Host 块,
        # 两个名字都解析到 lan_ip; 分成两块会让第二个名字落到别处。
        cfg = inventory_gen.ssh_config(load_inventory())
        block = [ln for ln in cfg.splitlines() if ln.startswith("Host studio-lan")]
        self.assertEqual(len(block), 1)
        self.assertEqual(block[0], "Host studio-lan studio-home-lan")

    def test_all_lab_lan_fast_paths_are_registered(self):
        # 回归: 这些别名原先只活在 MBP 手写 ssh config 里(事实源被破坏),
        # 现在必须全部在清单上 ⇒ 两机同一别名同一地址。
        from fleetlib import lan_aliases
        registered = {a for h in load_inventory() for a in lan_aliases(h)}
        for name in ("studio-lan", "studio-home-lan", "unit-studio-lan",
                     "compute-i9-lan", "um870-lan", "bot-01-lan"):
            self.assertIn(name, registered)

    def test_lan_block_fails_fast_across_segments(self):
        # 生成段两机共用, LAN 地址在别的网段本就不可达 ⇒ 必须给短超时,
        # 否则「不在同网段」会表现为长时间干等。
        cfg = inventory_gen.ssh_config(load_inventory())
        lan_block = cfg.split("Host studio-lan studio-home-lan")[1].split("Host ")[0]
        self.assertIn("ConnectTimeout 6", lan_block)

    def test_unmanaged_entries_are_marked_unverified(self):
        # 未纳管 = 未经核实: 投影里必须带「（待核）」限定, 别把登记值当事实。
        md = inventory_gen.inventory_md(load_inventory())
        row = [ln for ln in md.splitlines() if ln.startswith("| `muse`")]
        self.assertTrue(row, "muse 行缺失")
        self.assertIn("（待核）", row[0])

    def test_proxyjump_only_for_via_hosts(self):
        gw = host(id="gw", role="lab-gw")
        leaf = host(id="leaf", reach="via", via="gw", lan_ip="192.168.77.5")
        cfg = inventory_gen.ssh_config([gw, leaf])
        self.assertEqual(cfg.count("ProxyJump gw"), 1)

    def test_ansible_hosts_precede_sections(self):
        text = inventory_gen.ansible_inventory(load_inventory())
        first_section = text.index("[")
        self.assertIn("ansible_host=", text[:first_section])

    def test_ansible_inventory_uses_ssh_aliases_not_raw_ips(self):
        # 回归:裸 IP 会绕过 ssh 配置里的 IdentityFile/ProxyJump(曾导致 publickey 被拒)
        text = inventory_gen.ansible_inventory(load_inventory())
        self.assertNotRegex(text, r"ansible_host=\d+\.\d+\.\d+\.\d+")
        self.assertNotIn("ProxyJump", text)
        self.assertIn("bot-02 ansible_host=bot-02 ansible_user=root", text)

    def test_render_is_deterministic(self):
        hs = load_inventory()
        self.assertEqual(inventory_gen.render(hs), inventory_gen.render(copy.deepcopy(hs)))


if __name__ == "__main__":
    unittest.main()
