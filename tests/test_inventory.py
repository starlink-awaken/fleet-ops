import copy
import json
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import inventory_gen  # noqa: E402
from fleetlib import (  # noqa: E402
    CANONICAL_ROLES,
    active,
    endpoint_reach,
    load_endpoints,
    load_inventory,
    validate,
    validate_endpoints,
)


def host(**kw):
    base = dict(id="a-01", access_name="unit-node-01", display_name="测试节点", aliases=[], role="worker", tier="T2", zone="lab", os="linux",
                status="active", reach="lan", lan_ip="192.168.77.9")
    base.update(kw)
    return base


def endpoint(**kw):
    base = dict(id="ep-01", host="a-01", port=8000, service="omlx", transport="http",
                api="openai-v1", bind="192.168.77.9", status="active")
    base.update(kw)
    return base


DNS_HEALTH = {
    "type": "dns",
    "name": "ops.remote.svc.unit.internal",
    "expected_a": "100.127.82.84",
    "zone": "remote.svc.unit.internal",
    "soa_serial": 2026112701,
}

HTTPS_HEALTH = {
    "type": "https-summary",
    "name": DNS_HEALTH["name"],
    "path": "/ops/summary",
    "source": "unit-mac-03",
    "ca_sha256": "ab7ed1936b019051f5226a840fdc97e71e1189f05f2c36be90b5e03b6026b94c",
}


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
            # notes/wol_mac/macs 豁免: MAC 形似 IPv6 字面量, 但它是设备身份不是地址
            # (wol_mac 早已豁免; 2026-12-04 网络设施清单新增 macs = [...] 同理)
            if line.lstrip().startswith("#") or line.startswith(("notes", "wol_mac", "macs")):
                continue
            self.assertNotRegex(line, r"\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){3,}\b", line)

    def test_every_active_host_has_node_types_and_canonical_role(self):
        hosts = load_inventory()
        by_id = {h["id"]: h for h in hosts}
        for h in hosts:
            with self.subTest(host_id=h["id"]):
                self.assertNotIn("note", h, f"{h['id']}: 应统一使用 notes 而非 note")
                self.assertIn(h.get("role"), CANONICAL_ROLES, f"{h['id']}: role 非规范枚举")
                if h.get("status") in ("active", "optional"):
                    self.assertTrue(h.get("node_types"), f"{h['id']}: 缺少 node_types 分类")
        self.assertEqual((by_id["studio-01"]["access_name"], by_id["studio-01"]["role"]), ("unit-mac-01", "inference"))
        self.assertEqual((by_id["unit-studio-01"]["access_name"], by_id["unit-studio-01"]["role"]), ("unit-mac-02", "inference"))
        self.assertEqual((by_id["infra-net-01"]["access_name"], by_id["infra-net-01"]["tier"]), ("unit-net-01", "T0"))


class ValidationRules(unittest.TestCase):
    def test_node_types_allow_multiple_labels_and_legacy_rows(self):
        for fields in ({}, {"node_types": []}, {"node_types": ["compute", "storage"]}):
            with self.subTest(fields=fields):
                self.assertEqual(validate([host(**fields)]), [])

    def test_node_types_reject_invalid_values(self):
        for value in ("ops", False, None, [["ops"]], ["unknown"], ["ops", "ops"]):
            with self.subTest(value=value):
                errors = validate([host(node_types=value)])
                self.assertEqual(len(errors), 1)
                self.assertIn("node_types", errors[0])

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
            "compute-i9-01-lb-worker": ("compute-i9-01", 8080, "100.99.19.109", "active"),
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
        # nas: 2026-11-08 实测全 closed; 2026-12-01 降级为 optional (由 unit-nas-01 接替); SSH 关 ⇒ 无 ssh_alias。
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertIn("nas", by_id)
        h = by_id["nas"]
        self.assertEqual(h["lan_ip"], "192.168.31.180")
        self.assertEqual(h["zone"], "home")
        self.assertEqual(h["status"], "optional")
        self.assertNotIn("ssh_alias", h)

    def test_control_01_lan_ip_registered(self):
        # ⚠ 2026-11-11 硬件换代为 Mac mini M6/16G ⇒ DHCP 租约变更
        # ⇒ ⚠ 2026-11-12 21:3x 实测 en0 = 192.168.31.184（⚠ 台账已同步）
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertEqual(by_id["control-01"]["lan_ip"], "192.168.31.184")

    def test_infer_01_lan_ips_registered(self):
        by_id = {h["id"]: h for h in load_inventory()}
        self.assertEqual(by_id["infer-01"]["lan_ip"], "192.168.77.2")
        self.assertEqual(by_id["infer-01"]["lan_ips"], ["192.168.77.2"])

    def test_unknown_host_rejected(self):
        errs = validate_endpoints([host()], [endpoint(host="ghost")])
        self.assertTrue(any("不在机器清单里" in e for e in errs))

    def test_duplicate_socket_rejected(self):
        errs = validate_endpoints([host()], [endpoint(), endpoint(id="ep-02")])
        self.assertTrue(any("端点冲突" in e for e in errs))

    def test_dual_transport_preserves_socket_uniqueness(self):
        h = host(tailnet_ip="100.111.221.105")
        dns = endpoint(port=53, bind=h["tailnet_ip"], transport="tcp+udp", service="coredns")
        self.assertEqual(validate_endpoints([h], [dns]), [])
        tcp = dict(dns, id="ep-02", transport="tcp")
        self.assertTrue(any("端点冲突" in e for e in validate_endpoints([h], [dns, tcp])))

    def test_health_validation_checks_dns_contract(self):
        h = host(tailnet_ip="100.111.221.105")
        dns = endpoint(port=53, bind=h["tailnet_ip"], transport="tcp+udp", service="coredns",
                       health=dict(DNS_HEALTH))
        self.assertEqual(validate_endpoints([h], [dns]), [])
        for field, value in (
            ("type", "unknown"), ("name", "outside.example"), ("name", "-wrong.remote.svc.unit.internal"),
            ("zone", "*.unit.internal"), ("expected_a", "::1"), ("expected_a", 123),
            ("soa_serial", True), ("soa_serial", 2**32), ("unexpected", "value"),
        ):
            with self.subTest(field=field, value=value):
                bad = dict(dns, health=dict(DNS_HEALTH, **{field: value}))
                self.assertTrue(any(f"health.{field}" in e for e in validate_endpoints([h], [bad])))
        for field, value in (("bind", "*"), ("transport", "tcp")):
            with self.subTest(endpoint_field=field):
                bad = dict(dns, **{field: value})
                self.assertTrue(any("health" in e for e in validate_endpoints([h], [bad])))

    def test_health_validation_checks_https_contract(self):
        hosts = [host(), host(id="unit-mac-03")]
        summary = endpoint(port=9443, bind="*", transport="https", service="ops-https",
                           health=dict(HTTPS_HEALTH))
        self.assertEqual(validate_endpoints(hosts, [summary]), [])
        for field, value in (
            ("name", "https://ops.remote.svc.unit.internal"), ("path", "//ops/summary"),
            ("path", "/ops/../admin/summary"), ("path", "/ops/summary?unsafe=true"),
            ("source", "ghost"), ("source", ["unit-mac-03"]), ("ca_sha256", "z" * 64),
        ):
            with self.subTest(field=field, value=value):
                bad = dict(summary, health=dict(HTTPS_HEALTH, **{field: value}))
                self.assertTrue(any(f"health.{field}" in e for e in validate_endpoints(hosts, [bad])))
        missing = dict(HTTPS_HEALTH)
        del missing["ca_sha256"]
        for bad in (dict(summary, health=missing), dict(summary, health=[]),
                    dict(summary, transport="http")):
            with self.subTest(endpoint=bad):
                self.assertTrue(any("health" in e for e in validate_endpoints(hosts, [bad])))

    def test_https_expiry_threshold_is_an_optional_bounded_integer(self):
        hosts = [host(), host(id="unit-mac-03")]
        for days in (1, 30, 180):
            with self.subTest(days=days):
                summary = endpoint(port=9443, bind="*", transport="https", service="ops-https",
                                   health=dict(HTTPS_HEALTH, expiry_warn_days=days))
                self.assertEqual(validate_endpoints(hosts, [summary]), [])
        for days in (True, 0, -1, 181, "30", 30.0, None):
            with self.subTest(days=days):
                summary = endpoint(port=9443, bind="*", transport="https", service="ops-https",
                                   health=dict(HTTPS_HEALTH, expiry_warn_days=days))
                self.assertTrue(any("health.expiry_warn_days" in error for error in validate_endpoints(hosts, [summary])))
        hosts[0]["tailnet_ip"] = "100.127.82.84"
        dns = endpoint(port=53, bind=hosts[0]["tailnet_ip"], transport="tcp+udp", service="coredns",
                       health=dict(DNS_HEALTH, expiry_warn_days=30))
        self.assertTrue(any("health.expiry_warn_days" in error for error in validate_endpoints(hosts, [dns])))

    def test_https_gateway_requires_two_safe_distinct_paths_and_node_label(self):
        hosts = [host(), host(id="unit-mac-03")]
        gateway = {"liveness_path": "/healthz", "readiness_path": "/readyz", "node": "unit-node-02"}
        summary = endpoint(port=9443, bind="*", transport="https", service="ops-https",
                           health=dict(HTTPS_HEALTH, gateway=gateway))
        self.assertEqual(validate_endpoints(hosts, [summary]), [])
        for bad in (
            None, [], {}, dict(gateway, extra="unexpected"), dict(gateway, node=2),
            dict(gateway, node="-invalid"), dict(gateway, node="multi.label"),
            dict(gateway, node="a" * 64), dict(gateway, liveness_path=2),
            dict(gateway, liveness_path="//other"), dict(gateway, liveness_path="/../readyz"),
            dict(gateway, readiness_path="/readyz?check=1"), dict(gateway, readiness_path="/healthz"),
            dict(gateway, readiness_path=HTTPS_HEALTH["path"]),
        ):
            with self.subTest(gateway=bad):
                summary["health"]["gateway"] = bad
                self.assertTrue(any("health.gateway" in error for error in validate_endpoints(hosts, [summary])))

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

    def test_ports_projection_emits_health_only_when_defined(self):
        data = inventory_gen.ports_json([host()], [endpoint(), endpoint(id="ep-02", port=8001,
                                                                         health=HTTPS_HEALTH)])
        rows = {e["id"]: e for e in json.loads(data)["endpoints"]}
        self.assertNotIn("health", rows["ep-01"])
        self.assertEqual(rows["ep-02"].get("health"), HTTPS_HEALTH)

    def test_pilot_endpoints_use_registered_bindings_and_health(self):
        hosts = load_inventory()
        host_by_id = {h["id"]: h for h in hosts}
        data = json.loads(inventory_gen.ports_json(hosts, load_endpoints()))
        rows = {e["id"]: e for e in data["endpoints"]}
        for hid in ("infra-net-01", "infra-ops-01"):
            with self.subTest(host=hid):
                dns = rows.get(f"{hid}-coredns", {})
                self.assertEqual(dns.get("host"), hid)
                self.assertEqual(dns["bind"], host_by_id[hid]["tailnet_ip"])
                self.assertEqual((dns["port"], dns["transport"], dns["status"], dns["reach"]),
                                 (53, "tcp+udp", "active", "tailnet"))
                self.assertEqual(dns["health"], DNS_HEALTH)
        summary = rows.get("infra-net-01-ops-https", {})
        self.assertEqual(summary.get("host"), "infra-net-01")
        self.assertEqual((summary["bind"], summary["port"], summary["transport"], summary["status"]),
                         ("*", 9443, "https", "active"))
        self.assertEqual(summary["health"], dict(HTTPS_HEALTH, expiry_warn_days=30, gateway={
            "liveness_path": "/healthz", "readiness_path": "/readyz", "node": "unit-node-02",
        }))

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

    def test_node_types_project_taxonomy_and_labels(self):
        hosts = [host(node_types=["storage", "compute"]), host(id="legacy")]
        data = json.loads(inventory_gen.nodes_json(hosts))
        self.assertEqual(data["node_type_labels"], {
            "compute": "算力", "storage": "存储", "memory": "记忆", "bot": "Bot",
            "app": "应用", "ops": "管理", "network": "网络",
        })
        self.assertEqual([node["node_types"] for node in data["nodes"]], [["storage", "compute"], []])
        markdown = inventory_gen.inventory_md(hosts)
        self.assertIn("| 节点类型 |", markdown)
        self.assertIn("| 存储、算力 |", markdown)
        self.assertIn("| 待分类 |", markdown)

    def test_node_types_include_verified_roles_in_real_inventory(self):
        labels = {h["id"]: h["node_types"] for h in load_inventory() if h.get("node_types")}
        expected = {
            "infra-ops-01": ["ops"], "infra-net-01": ["network"],
            "exec-host-01": ["compute", "storage"], "studio-01": ["compute", "app"],
        }
        for host_id, types in expected.items():
            with self.subTest(host_id=host_id):
                self.assertTrue(set(types).issubset(labels.get(host_id, [])))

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
        # 地址取清单现值而不写死字面量: DHCP 漂移后仍断言"lan 块指向清单登记的 lan_ip"。
        hosts = {h["id"]: h for h in load_inventory()}
        lan_ip = hosts["studio-01"]["lan_ip"]
        cfg = inventory_gen.ssh_config(load_inventory())
        self.assertIn(f"Host studio-lan studio-home-lan\n    HostName {lan_ip}", cfg)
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
        unmanaged = host(id="pending-peer", access_name="cloud-node-99",
                         display_name="待核节点", status="unregistered",
                         reach="tailnet", tailnet_name="pending-peer",
                         tailnet_ip="100.90.203.99")
        md = inventory_gen.inventory_md([unmanaged])
        row = [ln for ln in md.splitlines() if "| `pending-peer` |" in ln]
        self.assertTrue(row, "unregistered 行缺失")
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


class RetiredHostStatus(unittest.TestCase):
    """主机级 status="retired"(2026-12-11 引入)的契约。

    背景:embp2014 退役(创造者裁决「先不用管」)⇒ 它退出服务扫描与告警面,
    但它仍是**已核实**的实物 ⇒ 与 unregistered(从未核实)不是同一件事, 不能混为一谈。
    ⚠ 端点侧另有 ENDPOINT_STATUSES(active/planned/retired), 那是端点状态, 不是主机状态。
    """

    def retired_host(self, **kw):
        base = dict(id="a-02", access_name="unit-node-02", status="retired", os="macos",
                    reach="tailnet", tailnet_ip="100.64.0.2", ssh_alias="a-02-ts", ssh_user="root")
        base.update(kw)
        return host(**base)

    def test_retired_is_a_legal_host_status(self):
        self.assertEqual(validate([self.retired_host()]), [])

    def test_retired_host_is_not_counted_as_managed(self):
        # 退役 ≠ 在役 ⇒ 不进「已纳管」台数(退役的机器不该占在役面)。
        hosts = [host(id="a-01", access_name="unit-node-01", status="active"), self.retired_host()]
        self.assertEqual([h["id"] for h in active(hosts)], ["a-01"])

    def test_retired_host_keeps_its_ssh_entry(self):
        # 退役 = 退出运维面, 不等于抹掉实物 ⇒ break-glass 还要能连 ⇒ SSH 入口保留。
        text = inventory_gen.ssh_config([self.retired_host()])
        self.assertIn("Host a-02 a-02-ts", text)
        self.assertIn("HostName 100.64.0.2", text)

    def test_retired_host_stays_connectable_in_the_iterm_projection(self):
        # 投影不许对「其实能连」的机器说 unavailable ⇒ 必须与 ssh_config 的取舍一致,
        # 否则 iterm2-fleet.json 就成了一个说假话的副事实源。
        row = json.loads(inventory_gen.iterm2_fleet_json([self.retired_host()]))["hosts"][0]
        self.assertTrue(row["ssh_eligible"])
        self.assertEqual(row["ssh_access_state"], "generated")
        self.assertEqual(row["status"], "retired")

    def test_retired_host_is_not_projected_as_unverified(self):
        # unregistered 的投影要写「待核」(从未核实); retired 是核实过的 ⇒ 不许带「待核」。
        md = inventory_gen.inventory_md([self.retired_host()])
        self.assertIn("已退役", md)
        self.assertNotIn("待核", md)


if __name__ == "__main__":
    unittest.main()
