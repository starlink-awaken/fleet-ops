import copy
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
