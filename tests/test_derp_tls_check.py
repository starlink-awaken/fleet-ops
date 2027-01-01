"""derp_tls_check 单元测试: 覆盖全健康、单点失败 warn、多点失败 crit 与证书临期告警。

另有两处与本文件主题直接相关、不可省的自证:
- fake 探针对收到的 ``cert_sha256`` **真断言**(值必须等于工具 DERP_ENDPOINTS 声明的那一个),
  期望值一律从工具取, 本文件不另写一份;
- 夹具地图必须与工具的端点声明同步(工具改了 DERP_ENDPOINTS ⇒ 这里直接报"夹具不同步")。

⚠ 2026-12-09 起 900 与 901 指向**同一台物理中继**(derp.fshwjw.top)⇒ ⇒
  ① 探针按**物理端点**去重(同一台机只打一次 TLS)⇒ ⇒ "每个端点都被拨测过"改成按
     **(host, port, pin) 去重后的集合**断言(按 hostname 建字典会把两条并成一条 ⇒
     静默漏测就查不出来了);
  ② 两个 region 的读数必然相同 ⇒ ⇒ "同机一个 region 坏、另一个好"这条场景
     **探针路径上已经造不出来** ⇒ ⇒ 改由 update_alerts 的直接单测来锁死
     (告警按 host 聚合: 任一 region 失败即告警, 全部通过才恢复)。
"""
import contextlib
import io
import json
import sys
import tempfile
import tomllib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import derp_tls_check  # noqa: E402
import fleetlib  # noqa: E402

# 告警主机固定值: run() 默认取 local_host_id()/主机名, 随机器变 ⇒ 断言不可复现。
MAP_HOST = "test-derp-host"

# ⚠ 所有用例都必须注入 egress_fn: run() 默认会**实测本机有没有直连出口**
#   (站点机走代理 ⇒ 没有 ⇒ 拨测会被判为「不适用」⇒ ⇒ 同一份测试在不同机器上
#   给出不同结果)⇒ ⇒ 断言不许依赖「这台机器恰好装了什么」⇒ ⇒ 一律注入固定值。


# 生效 DERP 地图的仓内夹具从当前 DERP SSOT 派生。
# 这样新增 Region（例如 908）或撤下冷备时，夹具不会继续伪造旧控制面。

_REPO_ROWS = {
    row["region_id"]: row
    for row in tomllib.loads(Path(derp_tls_check.DERP_MAP_CONFIG).read_text(encoding="utf-8"))["region"]
}


def _fixture_map_from_repo():
    regions = {}
    for endpoint in derp_tls_check.DERP_ENDPOINTS:
        rid = endpoint["region_id"]
        row = _REPO_ROWS[rid]
        node = {
            "Name": endpoint["label"],
            "RegionID": rid,
            "HostName": endpoint["hostname"],
            "IPv4": row.get("ipv4", ""),
            "IPv6": "",
            "CertName": row.get("cert_name", ""),
            "STUNPort": 3478,
            "DERPPort": endpoint["port"],
        }
        regions[str(rid)] = {
            "RegionID": rid,
            "RegionCode": row.get("code", endpoint["label"]),
            "RegionName": row.get("name", endpoint["label"]),
            "Nodes": [node],
        }
    return {"Regions": regions}


EFFECTIVE_MAP = _fixture_map_from_repo()


def fake_map_reader():
    """夹具地图读取器: 恒返回 EFFECTIVE_MAP, 不碰本机 tailscale CLI。"""
    return EFFECTIVE_MAP


# 期望的拨测调用: **物理端点**去重后的 (hostname, port, cert_sha256) 集合。
# 期望值从工具的 DERP_ENDPOINTS 取, 不在本文件另写一份 ⇒ 工具改端点时测试跟着变。
# ⚠ 用**集合**而不是按 hostname 建的字典: 900/901 同主机, 字典会把两条并成一条。
EXPECTED_TARGETS = sorted({
    (str(ep["hostname"]), int(ep["port"]), ep.get("cert_sha256"))
    for ep in derp_tls_check.DERP_ENDPOINTS
})
EXPECTED_REGION_COUNT = len(derp_tls_check.DERP_ENDPOINTS)
EXPECTED_HOSTS = {str(ep["host_id"]) for ep in derp_tls_check.DERP_ENDPOINTS}
EXPECTED_RESOLVES = {(host, check) for host in EXPECTED_HOSTS for check in ("derp-tls", "derp-cert", "derp-probe-skip")}


class DerpTlsCheckTests(unittest.TestCase):
    """纯注入探针/地图与 mock notify, 不触碰真实网络与用户态目录。"""

    def _record_call(self, seen, host, port, cert_sha256):
        """记录本次拨测调用, 并当场断言它是工具声明的那一次。

        工具把端点的 cert_sha256 以关键字透传给探针; 这里断言"收到的钉扎值 = 工具声明的钉扎值",
        于是工具若把钉扎静默丢掉(kwargs 变空), 本测试必红 —— 不再是"接住了就扔"。
        """
        seen.append((host, port, cert_sha256))
        self.assertIn((host, port, cert_sha256), EXPECTED_TARGETS, "拨测了 DERP_ENDPOINTS 之外的端点")

    def test_fixture_matches_tool_endpoint_declaration(self):
        """夹具自检: 夹具里的端点集合必须等于工具的 DERP_ENDPOINTS。

        目的: 工具改了端点声明而夹具没跟上时, 报错要直接指向"夹具与工具不同步",
        而不是让别的用例以 `AssertionError: 1 != 2` 这种无意义的形式炸出来。
        """
        endpoints, missing, unsupported = derp_tls_check.select_endpoints(EFFECTIVE_MAP)
        self.assertEqual(missing, [], "夹具少了工具声明的区域")
        self.assertEqual(unsupported, [], "夹具里有工具不支持的区域")
        self.assertEqual(endpoints, list(derp_tls_check.DERP_ENDPOINTS), "夹具与 DERP_ENDPOINTS 不同步")

    def test_all_healthy_resolves_alerts_and_writes_state(self):
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 20.5, "cert_days_left": 60.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: True, notify_on=True, probe_fn=fake_probe, state_dir=sd,
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["ok_count"], EXPECTED_REGION_COUNT)
            self.assertEqual(out["failed_count"], 0)
            # 被拨测的**物理端点**集合必须与工具声明一致(防"某个端点根本没被拨测"的静默漏测)
            self.assertEqual(sorted(seen), EXPECTED_TARGETS)
            # 900 与 901 同机 ⇒ 一次 TLS 握手 ⇒ 拨测次数应等于物理端点数(不是 region 数)
            self.assertEqual(out["probe_count"], len(EXPECTED_TARGETS))
            self.assertEqual(len(seen), len(EXPECTED_TARGETS))
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                EXPECTED_RESOLVES | {(MAP_HOST, "derp-map")},
            )
            saved = json.loads((sd / "derp_tls.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["ok_count"], EXPECTED_REGION_COUNT)
            self.assertEqual(len(saved["endpoints"]), EXPECTED_REGION_COUNT)

    def test_shared_relay_failure_marks_every_region_on_that_relay_failed(self):
        """同一台中继挂 ⇒ 它承载的**每个 region** 都算失败 ⇒ 聚合成一条 crit 告警。

        这是去重之后的必然结果: 一次物理拨测的结果回填到该中继的所有 region。
        """
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": False, "latency_ms": 21.0, "cert_days_left": None,
                    "error": "ConnectionResetError: [Errno 54]"}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: True, notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["failed_count"], EXPECTED_REGION_COUNT)
            self.assertEqual(out["ok_count"], 0)
            self.assertEqual(sorted(seen), EXPECTED_TARGETS)
            # 每个物理 host 各发一条聚合告警，不按 region 重复发送。
            # 清单中 expected_offline 的宿主（属主已知并接受离线）按 info 呈现。
            offline_hosts = {str(h["id"]) for h in fleetlib.load_inventory() if h.get("expected_offline")}
            sent = [(c.args[0], c.args[1], c.args[2]) for c in m_send.call_args_list]
            self.assertEqual(
                {(host, check, sev) for host, check, sev in sent},
                {(host, "derp-tls", "info" if host in offline_hosts else "crit")
                 for host in EXPECTED_HOSTS},
            )
            # 地图本身健康 ⇒ 解 derp-map；失败端点的 derp-tls/derp-cert 不得被解。
            resolved_pairs = [c.args for c in m_resolve.call_args_list]
            self.assertIn((MAP_HOST, "derp-map"), resolved_pairs)
            self.assertNotIn((MAP_HOST, "derp-tls"), resolved_pairs)
            self.assertFalse(any(check == "derp-tls" for _, check in resolved_pairs))
            self.assertFalse(any(check == "derp-cert" for _, check in resolved_pairs))

    def test_alerts_are_aggregated_per_host_not_per_region(self):
        """同机两个 region **只坏一个**时: 必须告警, 且**不得**被同机另一个 region 的成功 resolve 掉。

        这是 2026-12-09 的核心回归点: 900 与 901 落在同一个 host_id ⇒ 告警键(host/check)
        会撞车 ⇒ ⇒ 若还"逐端点 resolve", 失败会被静默吞掉。
        ⚠ 探针路径上造不出这种混合结果(同一物理端点只拨一次)⇒ ⇒ 这里直接喂
        update_alerts 一份"同机一好一坏"的读数。
        """
        out = {
            "ts": 0.0, "ok_count": 1, "failed_count": 1, "total": 2, "probe_count": 2,
            "map_status": "OK", "missing_regions": [], "unsupported_regions": [],
            "endpoints": [
                {"host_id": "tencent-sh", "label": "derp-bj", "hostname": "derp.fshwjw.top",
                 "port": 8443, "region_id": 901, "ok": False, "latency_ms": 21.0,
                 "cert_days_left": None, "error": "TimeoutError: timed out", "phase": "TCP",
                 "http_status": None},
                {"host_id": "tencent-sh", "label": "derp-sh", "hostname": "derp.fshwjw.top",
                 "port": 8443, "region_id": 900, "ok": True, "latency_ms": 30.0,
                 "cert_days_left": 45.0, "error": None, "phase": "HTTP", "http_status": 200},
            ],
        }
        with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
             mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
            derp_tls_check.update_alerts(out, MAP_HOST, 14.0)

        m_send.assert_called_once()
        hid, check, sev, msg = m_send.call_args.args
        self.assertEqual((hid, check, sev), ("tencent-sh", "derp-tls", "warn"))
        self.assertIn("derp-bj", msg)
        # 失败的那台机**不得**被同机另一个 region 的成功 resolve 掉
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertNotIn(("tencent-sh", "derp-tls"), resolved)
        self.assertIn((MAP_HOST, "derp-map"), resolved)

    def test_expiring_cert_warns_while_tls_stays_resolved(self):
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            days = 7.5 if host == "derp.fshwjw.top" else 50.0
            return {"ok": True, "latency_ms": 28.0, "cert_days_left": days, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(egress_fn=lambda: True, notify_on=True, probe_fn=fake_probe, state_dir=Path(td), cert_warn_days=14.0,
                                   map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(sorted(seen), EXPECTED_TARGETS)
            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("tencent-sh", "derp-cert", "warn"))
            self.assertIn("7.5 天后过期", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertIn(("tencent-sh", "derp-tls"), resolved)
            self.assertNotIn(("tencent-sh", "derp-cert"), resolved)

    def test_unregistered_region_is_filtered_out_and_only_drifts_the_map(self):
        """夹具里多放一个不在 DERP_ENDPOINTS 里的 region ⇒ 不被拨测、不产生端点告警, 只让地图报 DRIFT。

        覆盖的是 select_endpoints() 的 unsupported 分支: 区域在 CUSTOM_REGIONS 范围内但不在册
        ⇒ 记入 unsupported_regions ⇒ map_status=DRIFT ⇒ 只发一条 derp-map 告警,
        该 region 本身不产生任何拨测, 也不产生 derp-tls / derp-cert 端点告警。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        regions["909"] = {
            "RegionID": 909,
            "RegionCode": "unregistered",
            "Nodes": [
                {
                    "Name": "x",
                    "RegionID": 909,
                    "HostName": "derp.unregistered.example",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        }
        drift_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 15.0, "cert_days_left": 40.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: True, 
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: drift_map, map_alert_host=MAP_HOST,
                )

            # 未在册的 region: 不被拨测
            self.assertNotIn(("derp.unregistered.example", 8443, None), seen)
            self.assertEqual(sorted(seen), EXPECTED_TARGETS)
            # 地图进入 DRIFT: 未在册区域被记成 unsupported, 在册区域一个不少
            self.assertEqual(out["map_status"], "DRIFT")
            self.assertEqual(out["unsupported_regions"], [909])
            self.assertEqual(out["missing_regions"], [])
            # 只有一条 derp-map 告警(warn: 在册端点仍可用), 且不含任何端点告警
            self.assertEqual([c.args[:2] for c in m_send.call_args_list], [(MAP_HOST, "derp-map")])
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), (MAP_HOST, "derp-map", "warn"))
            self.assertIn("909", msg)
            # 端点侧照常恢复, 未在册的 region 不在其中
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(resolved, EXPECTED_RESOLVES)

    def test_region_outside_custom_regions_is_ignored_entirely(self):
        """不在 CUSTOM_REGIONS 范围内的 region ⇒ 连 DRIFT 都不产生(被 select_endpoints 直接跳过)。

        与上一条的区别: 905 在 range(900,1000) 内 ⇒ 记 unsupported ⇒ 报 DRIFT;
        而 1 不在范围内 ⇒ 直接跳过 ⇒ 既不拨测也不产生任何告警, map_status 仍是 OK。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        regions["1"] = {
            "RegionID": 1,
            "RegionCode": "other",
            "Nodes": [
                {
                    "Name": "y",
                    "RegionID": 1,
                    "HostName": "derp.other.example",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        }
        ignored_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 16.0, "cert_days_left": 41.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: True, 
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: ignored_map, map_alert_host=MAP_HOST,
                )

            # 不产生拨测, 也不产生任何告警
            self.assertNotIn(("derp.other.example", 8443, None), seen)
            self.assertEqual(sorted(seen), EXPECTED_TARGETS)
            self.assertEqual(out["map_status"], "OK")
            self.assertEqual(out["unsupported_regions"], [])
            self.assertEqual(out["missing_regions"], [])
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                EXPECTED_RESOLVES | {(MAP_HOST, "derp-map")},
            )

    def test_pinned_region_falls_out_of_probe_set(self):
        """节点形态与在册形态不匹配时(这里是"有 IPv4 却按域名解析"的形态)⇒ 该 region 不被拨测。

        覆盖 node_matches 的"钉住/没钉住"两支: 在册端点没有 cert_sha256 ⇒ 要求节点无 IPv4
        且 CertName ∈ {'', hostname} ⇒ ⇒ 若控制台又写回了 IPv4, 匹配失败 ⇒ 该 region 记入
        unsupported(地图报 DRIFT), 且**不产生**任何端点拨测或端点告警。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        nodes = [dict(node) for node in EFFECTIVE_MAP["Regions"]["901"]["Nodes"]]
        nodes[0]["IPv4"] = "43.142.115.242"
        regions["901"] = dict(EFFECTIVE_MAP["Regions"]["901"], Nodes=nodes)
        pinned_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 15.0, "cert_days_left": 40.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: True, 
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: pinned_map, map_alert_host=MAP_HOST,
                )

            self.assertEqual(out["map_status"], "DRIFT")
            self.assertEqual(out["unsupported_regions"], [901])
            self.assertEqual(out["missing_regions"], [901])
            # 901 掉出地图匹配，但同物理端点的 900 仍保留，其余在册端点继续拨测。
            self.assertEqual(len(seen), len(EXPECTED_TARGETS))
            self.assertEqual(len(out["endpoints"]), EXPECTED_REGION_COUNT - 1)


class DerpEndpointDerivationTests(unittest.TestCase):
    """端点表由 config/derp_map.toml 派生(2026-12-09)—— 单一真源的守卫。"""

    def _write(self, td, body):
        p = Path(td) / "derp_map.toml"
        p.write_text(body, encoding="utf-8")
        return p

    def test_endpoints_are_derived_from_the_repo_expectation_file(self):
        """工具的端点表必须与仓内期望值文件**逐条对应**(不再手抄第二份)。"""
        import tomllib
        repo_toml = Path(derp_tls_check.DERP_MAP_CONFIG)
        rows = tomllib.loads(repo_toml.read_text(encoding="utf-8"))["region"]
        self.assertEqual(
            [ep["region_id"] for ep in derp_tls_check.DERP_ENDPOINTS],
            [row["region_id"] for row in rows],
        )
        for ep, row in zip(derp_tls_check.DERP_ENDPOINTS, rows):
            self.assertEqual(ep["hostname"], row["hostname"])
            self.assertEqual(ep["port"], row.get("port", 8443))
            self.assertEqual(ep["host_id"], row["host_id"])
            self.assertEqual(ep["label"], row["label"])

    def test_probe_region_cli_accepts_all_declared_regions(self):
        """隔离子进程入口必须覆盖端点真源中的新增 region。"""
        source = Path(derp_tls_check.__file__).read_text(encoding="utf-8")
        self.assertIn('choices=tuple(int(ep["region_id"]) for ep in DERP_ENDPOINTS)', source)

    def test_half_formed_expectation_is_rejected(self):
        """**半形态**期望值(域名 + 指纹钉住, 却没写 IPv4)必须报错, 不能静默带病运行。

        为什么: node_matches 的钉住那一支要求节点 IPv4 == hostname ⇒ 这种写法
        永远匹配不上 ⇒ 那个 region 会**静默掉出拨测集合**(看着像"在探", 其实没人看)。
        """
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, (
                '[[region]]\nregion_id = 901\nhostname = "derp.fshwjw.top"\nipv4 = ""\n'
                'cert_name = "sha256-raw:bd17d60d"\nhost_id = "tencent-sh"\nlabel = "derp-bj"\n'
            ))
            with self.assertRaises(derp_tls_check.EndpointConfigError) as ctx:
                derp_tls_check.load_endpoints(p)
        self.assertIn("形态自相矛盾", str(ctx.exception))

    def test_unpinned_expectation_with_ipv4_is_rejected(self):
        """没钉证书却写了 IPv4 ⇒ 同样与 node_matches 的契约冲突 ⇒ 报错。"""
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, (
                '[[region]]\nregion_id = 901\nhostname = "derp.fshwjw.top"\nipv4 = "43.142.115.242"\n'
                'cert_name = "derp.fshwjw.top"\nhost_id = "tencent-sh"\nlabel = "derp-bj"\n'
            ))
            with self.assertRaises(derp_tls_check.EndpointConfigError) as ctx:
                derp_tls_check.load_endpoints(p)
        self.assertIn("形态自相矛盾", str(ctx.exception))

    def test_pinned_expectation_derives_the_pin(self):
        """合法的钉住形态(裸 IP 当主机名)⇒ 派生出 cert_sha256, 且节点要 IPv4 == hostname。"""
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, (
                '[[region]]\nregion_id = 901\nhostname = "120.48.23.127"\nipv4 = "120.48.23.127"\n'
                'cert_name = "sha256-raw:1b0676"\nhost_id = "bd-bj"\nlabel = "derp-bj2"\nport = 8443\n'
            ))
            endpoints = derp_tls_check.load_endpoints(p)
        self.assertEqual(len(endpoints), 1)
        self.assertEqual(endpoints[0]["cert_sha256"], "1b0676")
        self.assertEqual(endpoints[0]["host_id"], "bd-bj")

    def test_missing_or_empty_expectation_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(derp_tls_check.EndpointConfigError):
                derp_tls_check.load_endpoints(Path(td) / "nope.toml")
            empty = self._write(td, "# 没有 [[region]]\n")
            with self.assertRaises(derp_tls_check.EndpointConfigError):
                derp_tls_check.load_endpoints(empty)


class DerpEgressGuardTests(unittest.TestCase):
    """本机**没有直连出口**时, 直连拨测在本机不适用 ⇒ ⇒ 不许报"拨测失败"(§0.77)。

    背景(2026-12-11 实测): 中枢 unit-mac-03 走救援代理, 没有直连出口 ⇒ tailscaled
    是经代理到 DERP 的 ⇒ 尾网与中继全部正常 ⇒ 但直连拨测每轮都超时 ⇒ ⇒ 报成
    "DERP 拨测失败" = **构造性假阴性** ⇒ 实测中枢 cycle.log 里连续 1857 次 FAIL。
    ⇒ ⇒ 判据与同仓兄弟 probes.d/derp_tcp.sh 的 FLEET_EGRESS **同一条**(不另立标准)。
    """

    def test_probing_resolves_stale_der_probe_skip_marker(self):
        def ok_probe(host, port, timeout, *, cert_sha256=None):
            return {"ok": True, "latency_ms": 10.0, "cert_days_left": 60.0,
                    "error": None, "phase": "HTTP", "http_status": 200}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send"), \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(egress_fn=lambda: True, notify_on=True, probe_fn=ok_probe,
                                   state_dir=Path(td), map_reader=fake_map_reader,
                                   map_alert_host=MAP_HOST, retries=0)
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertTrue({(h, "derp-probe-skip") for h in EXPECTED_HOSTS} <= resolved)

    def test_no_direct_egress_skips_probe_instead_of_failing(self):
        calls: list[str] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            calls.append(host)
            return {"ok": True, "latency_ms": 1.0, "cert_days_left": 60.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(egress_fn=lambda: False, notify_on=True,
                                         probe_fn=fake_probe, state_dir=sd,
                                         map_reader=fake_map_reader, map_alert_host=MAP_HOST)
            saved = json.loads((sd / "derp_tls.json").read_text(encoding="utf-8"))

        self.assertEqual(calls, [], "没有直连出口时**不许**去打 DERP(打了也测不到)")
        self.assertFalse(out["probe_applicable"])
        self.assertEqual(out["egress"], 0)
        self.assertEqual(out["skipped_count"], out["total"])
        self.assertEqual(out["failed_count"], 0, "不适用 ≠ 失败")
        self.assertEqual(out["ok_count"], 0)

        sent = {(c.args[0], c.args[1]): c.args[2] for c in m_send.call_args_list}
        self.assertNotIn(("tencent-sh", "derp-tls"), sent,
                         "拨测不适用时**不许**发 derp-tls 失败告警")
        self.assertEqual(sent.get(("tencent-sh", "derp-probe-skip")), "info",
                         "不适用要有自己独立的键 + info 级(只进日志, 不进菜单栏)")
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertIn(("tencent-sh", "derp-tls"), resolved, "旧的成功告警要解掉")
        self.assertIn(("tencent-sh", "derp-cert"), resolved)

        self.assertFalse(saved["probe_applicable"])
        self.assertEqual(saved["skipped_count"], saved["total"])
        for item in saved["endpoints"]:
            self.assertTrue(item.get("skipped"))
            self.assertEqual(item["phase"], "SKIP")
            self.assertIn("不适用", item["error"])

    def test_egress_criterion_matches_the_probe_script_sibling(self):
        """判据不许另立标准 ⇒ 必须与 probes.d/derp_tcp.sh 的 FLEET_EGRESS 同源。

        ⚠ 兄弟实现是**两半**: FLEET_EGRESS 由 tools/collect.py 的 PROBE 段算出
          (=1 有直连出口 / =0 没有), probes.d/derp_tcp.sh 消费它决定"要不要直连拨测"。
          ⇒ ⇒ 两半都要对齐, 少看一半就会漏掉"判据其实在别处"。
        """
        repo = Path(__file__).resolve().parent.parent
        probe_script = (repo / "probes.d" / "derp_tcp.sh").read_text(encoding="utf-8")
        self.assertIn("FLEET_EGRESS", probe_script, "兄弟实现必须仍在消费 FLEET_EGRESS")
        self.assertIn('SKIP_DERP', probe_script, "兄弟实现必须仍在用它跳过直连拨测")
        collector = (repo / "tools" / "collect.py").read_text(encoding="utf-8")
        self.assertIn("223.5.5.5 53", collector,
                      "FLEET_EGRESS 的判据是 TCP 连国内公共 DNS 的 53 端口")
        self.assertIn(('223.5.5.5', 53), derp_tls_check.EGRESS_PROBE_TARGETS,
                      "hub 侧工具必须与兄弟实现同判据")

    def test_egress_probe_uses_tcp_to_public_dns(self):
        """has_direct_egress 必须是**真的 TCP 连接**(不依赖 DNS 解析, 也不依赖 ICMP)。"""
        self.assertTrue(callable(derp_tls_check.has_direct_egress))
        with mock.patch.object(derp_tls_check.socket, "create_connection") as m_conn:
            m_conn.side_effect = OSError("no route")
            self.assertFalse(derp_tls_check.has_direct_egress(timeout=0.01))
            self.assertTrue(m_conn.called, "必须真的去连一次, 不能凭空判定")
            host, port = m_conn.call_args[0][0]
            self.assertEqual((host, port), ("223.5.5.5", 53))

            m_conn.reset_mock()
            m_conn.side_effect = None
            m_conn.return_value = mock.MagicMock()
            self.assertTrue(derp_tls_check.has_direct_egress(timeout=0.01))

    def test_console_wording_says_skip_not_fail(self):
        """日志措辞必须跟上: 「不适用」写 [SKIP], **不许**写 [FAIL]。

        为什么: 守卫生效后告警键已经对了, 但日志行还写着 [FAIL] ⇒ ⇒ 读日志的人照样
        以为中继坏了 ⇒⇒ 白噪声换个地方继续存在 ⇒⇒ 判据要落到**人能读到的那一行**。
        """
        out = {
            "ts": 0.0, "ok_count": 0, "failed_count": 0, "skipped_count": 1, "total": 1,
            "probe_count": 0, "egress": 0, "probe_applicable": False,
            "endpoints": [{"label": "derp-sh", "hostname": "derp.fshwjw.top", "port": 8443,
                           "ok": False, "skipped": True, "latency_ms": 0.0,
                           "cert_days_left": None, "error": derp_tls_check.SKIP_NO_EGRESS,
                           "phase": "SKIP", "http_status": None}],
            "map_status": "OK", "missing_regions": [], "unsupported_regions": [],
        }
        buf = io.StringIO()
        with mock.patch.object(derp_tls_check, "run", return_value=out), \
             mock.patch.object(sys, "argv", ["derp_tls_check.py"]):
            with contextlib.redirect_stdout(buf):
                derp_tls_check.main()
        text = buf.getvalue()
        self.assertIn("[SKIP]", text, "不适用必须写 [SKIP]")
        self.assertNotIn("[FAIL]", text, "不适用**不许**写 [FAIL]")
        self.assertIn("不适用", text)


    def _endpoints_for_target(self, target):
        endpoints, _, _ = derp_tls_check.select_endpoints(EFFECTIVE_MAP)
        return [
            ep for ep in endpoints
            if (ep["hostname"], int(ep["port"])) == (target[0], target[1])
        ]

    def test_flaky_first_failure_recovers_on_retry_without_alert(self):
        target = sorted(EXPECTED_TARGETS)[0]
        attempts: dict[tuple, int] = {}

        def flaky_probe(host, port, timeout, *, cert_sha256=None):
            key = (host, port, cert_sha256)
            attempts[key] = attempts.get(key, 0) + 1
            if key[0] == target[0] and key[1] == target[1] and attempts[key] == 1:
                return {"ok": False, "latency_ms": 5000.0, "cert_days_left": None,
                        "error": "TimeoutError: timed out", "phase": "TLS", "http_status": None}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 60.0,
                    "error": None, "phase": "HTTP", "http_status": 200}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve"):
                out = derp_tls_check.run(
                    egress_fn=lambda: True, notify_on=True, probe_fn=flaky_probe,
                    state_dir=Path(td), map_reader=fake_map_reader, map_alert_host=MAP_HOST,
                    retries=1, retry_pause=0,
                )

        self.assertEqual(out["ok_count"], EXPECTED_REGION_COUNT)
        self.assertEqual(out["failed_count"], 0)
        self.assertEqual(out["probe_count"], len(EXPECTED_TARGETS), "重试不能虚增物理端点计数")
        m_send.assert_not_called()
        for key, cnt in attempts.items():
            self.assertEqual(cnt, 2 if (key[0], key[1]) == (target[0], target[1]) else 1)

    def test_persistent_failure_alerts_only_after_retry_exhausted(self):
        target = sorted(EXPECTED_TARGETS)[0]
        attempts: dict[tuple, int] = {}

        def down_probe(host, port, timeout, *, cert_sha256=None):
            key = (host, port, cert_sha256)
            attempts[key] = attempts.get(key, 0) + 1
            if (key[0], key[1]) == (target[0], target[1]):
                return {"ok": False, "latency_ms": 5000.0, "cert_days_left": None,
                        "error": "TimeoutError: timed out", "phase": "TLS", "http_status": None}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 60.0,
                    "error": None, "phase": "HTTP", "http_status": 200}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve"):
                out = derp_tls_check.run(
                    egress_fn=lambda: True, notify_on=True, probe_fn=down_probe,
                    state_dir=Path(td), map_reader=fake_map_reader, map_alert_host=MAP_HOST,
                    retries=1, retry_pause=0,
                )

        affected = self._endpoints_for_target(target)
        self.assertTrue(affected)
        expected_failed_regions = len(affected)
        self.assertEqual(out["failed_count"], expected_failed_regions)
        for key, cnt in attempts.items():
            self.assertEqual(cnt, 2 if (key[0], key[1]) == (target[0], target[1]) else 1)
        derp_alerts = [c for c in m_send.call_args_list if c.args[1] == "derp-tls"]
        expected_hosts = {ep["host_id"] for ep in affected}
        self.assertEqual({c.args[0] for c in derp_alerts}, expected_hosts)

    def test_retries_zero_disables_retry_and_cli_default_is_one(self):
        target = sorted(EXPECTED_TARGETS)[0]
        calls = []

        def down_probe(host, port, timeout, *, cert_sha256=None):
            calls.append((host, port))
            if (host, port) == (target[0], target[1]):
                return {"ok": False, "latency_ms": 5000.0, "cert_days_left": None,
                        "error": "TimeoutError: timed out", "phase": "TLS", "http_status": None}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 60.0,
                    "error": None, "phase": "HTTP", "http_status": 200}

        with tempfile.TemporaryDirectory() as td:
            out = derp_tls_check.run(
                egress_fn=lambda: True, notify_on=False, probe_fn=down_probe,
                state_dir=Path(td), map_reader=fake_map_reader, retries=0,
            )
        n_target_calls = sum(1 for hp in calls if hp == (target[0], target[1]))
        self.assertEqual(n_target_calls, 1, "retries=0 时不许重试")
        self.assertGreater(out["failed_count"], 0)

        cli_out = {"map_status": "OK", "ok_count": 1, "total": 1, "endpoints": []}
        with mock.patch.object(derp_tls_check, "run", return_value=cli_out) as m_run, \
             mock.patch.object(sys, "argv", ["derp_tls_check.py"]):
            with contextlib.redirect_stdout(io.StringIO()):
                derp_tls_check.main()
        self.assertEqual(m_run.call_args.kwargs.get("retries"), 1, "CLI 默认必须带 1 次失败重试")


if __name__ == "__main__":
    unittest.main()


class ExpectedOfflineSeverityTest(unittest.TestCase):
    """清单 expected_offline 的宿主：拨测失败按 info 呈现（与 reach_severity 口径一致）。"""

    def test_expected_offline_host_downgrades_derp_tls_to_info(self):
        out = {
            "ts": 0.0, "ok_count": 6, "failed_count": 1, "total": 7, "probe_count": 7,
            "map_status": "OK", "missing_regions": [], "unsupported_regions": [],
            "endpoints": [
                {"host_id": "bwg3", "label": "derp-bwg3", "hostname": "176.122.177.208",
                 "port": 8443, "region_id": 903, "ok": False, "latency_ms": 21.0,
                 "cert_days_left": None, "error": "TimeoutError: timed out", "phase": "TCP",
                 "http_status": None},
            ],
        }
        with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
             mock.patch.object(derp_tls_check.notify, "resolve"):
            derp_tls_check.update_alerts(out, MAP_HOST, 14.0, expected_offline={"bwg3"})

        hid, check, sev, _msg = m_send.call_args.args
        self.assertEqual((hid, check, sev), ("bwg3", "derp-tls", "info"))

    def test_without_expected_offline_stays_warn(self):
        out = {
            "ts": 0.0, "ok_count": 6, "failed_count": 1, "total": 7, "probe_count": 7,
            "map_status": "OK", "missing_regions": [], "unsupported_regions": [],
            "endpoints": [
                {"host_id": "bwg3", "label": "derp-bwg3", "hostname": "176.122.177.208",
                 "port": 8443, "region_id": 903, "ok": False, "latency_ms": 21.0,
                 "cert_days_left": None, "error": "TimeoutError: timed out", "phase": "TCP",
                 "http_status": None},
            ],
        }
        with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
             mock.patch.object(derp_tls_check.notify, "resolve"):
            derp_tls_check.update_alerts(out, MAP_HOST, 14.0)
        hid, check, sev, _msg = m_send.call_args.args
        self.assertEqual((hid, check, sev), ("bwg3", "derp-tls", "warn"))
