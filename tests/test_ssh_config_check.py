"""ssh 生成段「是否真的生效」的机器检查(2026-12-11, 台账 §0.82)。

背景(实测): control-01 的 `~/.ssh/config` 把生成段 Include 放在了一个 `Host` 块**内部**
⇒ ⇒ ssh 实测: Include 落在 Host 块内部时, 它自己的 Host 段**完全不生效**
⇒ ⇒ 108 个生成别名里 **100 个**解析不出来(返回字面名)⇒ ⇒ 那台机几乎无法用车队别名
ssh 任何一台机 ⇒ ⇒ 而它**不报错** ⇒ ⇒ 只看「ssh -G 有结果」会以为正常
⇒ ⇒ 「有结果」≠「结果对」⇒ ⇒ 必须有一个**问 ssh 自己**的检查。

契约(本文件逐条钉住):
  ① **include-placement**: 生成段 Include 必须排在第一个 `Host` 块之前
     ⇒⇒ 晚于 ⇒⇒ 报 crit(整段静默失效)。
  ② **alias-inert**: `ssh -G <别名>` 解析出的 hostname **解析成字面名**(= 别名自己)
     ⇒⇒ 整段没生效 ⇒⇒ 报 crit(端到端判据: 直接问 ssh 自己, 不读文件猜)。
     ⚠ 2026-12-21 订正: 生成段对同网段别名用 Match host + exec(nc 探测) 做
     「LAN 优先 / tailnet 回退」⇒⇒ 同一别名声明两个地址; 另有别名声明 MagicDNS 域名
     ⇒⇒ 解析出的 IP 由 DNS 决定 ⇒⇒ 机器不可判 ⇒⇒ 命中另一候选只记 note, 不报 crit。
  ③ **known-hosts-gap**: 解析到**本机适用**的地址却没在 known_hosts 里 ⇒⇒ 报 warn
     ⇒⇒ 补键须走双向抓键比对(不许 TOFU)⇒⇒ 本工具只**报**不**补**。
  ④ **不适用 ≠ 失败**: 与本机不同网段的 LAN 地址 ⇒⇒ 跨网段不通 ⇒⇒ **不报缺口**,
     只在 notes 里说明理由。
  ⑤ **读不到 ≠ 没有**: config/生成段读不到 ⇒⇒ 状态 undecidable ⇒⇒ 退出码 2
     ⇒⇒ 绝不当成「一切正常」。

用例 hermetic: 全部在临时目录里造配置/生成段/known_hosts ⇒⇒ 不读任何真机状态。
"""
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import ssh_config_check as scc  # noqa: E402


FLEET_FILE = None
FLEET = """# 生成段
Host unit-mac-03 unit-mini-01
    HostName 100.93.88.38
    User xiamingxing

Host studio-01 studio studio-ts
    HostName 100.85.78.34
    User xiamingxing

Host studio-lan
    HostName 192.168.77.202
    User xiamingxing

Host nas home-nas-01
    HostName 192.168.31.180
    User xiamingxing
"""


class SshConfigCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ssh-config-check-"))
        self.fleet = self.tmp / "ssh_config.fleet"
        self.fleet.write_text(FLEET, encoding="utf-8")
        global FLEET_FILE
        FLEET_FILE = self.fleet
        self.config = self.tmp / "config"
        self.known = self.tmp / "known_hosts"
        self.known.write_text("100.93.88.38 ssh-ed25519 AAAATESTHUB\n", encoding="utf-8")
        # 本机网段: 家庭网段(与车队 LAN 不同网段 ⇒ LAN 别名不适用)
        self.subnets = [scc.ipaddress.ip_network("192.168.31.0/24")]

    @staticmethod
    def all_ok():
        """全部别名都解析到生成段声明的地址(= 生效的样子)。"""
        return scc.parse_fleet(Path(FLEET_FILE))

    @staticmethod
    def prober(address):
        """替身探针: **nas 的 22 端口不通**(现场实测)⇒ ⇒ 判成不可达 ⇒ ⇒ 不适用。"""
        return address != "192.168.31.180"

    def resolver(self, mapping):
        """替身解析器: 只认 mapping 里给的, 其余返回字面名(模拟「静默失效」)。"""
        def _resolve(alias, _config):
            return mapping.get(alias, alias)
        return _resolve

    def check(self, resolver_map, config_text=None, use_subnets=True, prober=None):
        if config_text is not None:
            self.config.write_text(config_text, encoding="utf-8")
        # ⚠ 网段注入 ⇒ ⇒ 单测不读真机网络
        # ⚠ 探针也注入 ⇒ ⇒ 单测不连任何真机
        return scc.check(self.config, self.fleet, self.known,
                         self.resolver(resolver_map),
                         subnets=self.subnets, use_subnets=use_subnets,
                         prober=prober or self.prober)

    # ── ① include 位置 ──────────────────────────────────────────────────
    def test_include_before_first_host_block_is_ok(self):
        text = ("Include /path/generated/ssh_config.fleet\n"
                "Host *\n"
                "    User xiamingxing\n")
        out = self.check({"unit-mac-03": "100.93.88.38", "studio-01": "100.85.78.34",
                          "studio-lan": "192.168.77.202", "nas": "192.168.31.180"},
                         config_text=text)
        self.assertNotIn("include-placement", [f["kind"] for f in out["findings"]])

    def test_include_after_first_host_block_is_crit(self):
        """⚠ 这正是 control-01 那天的真实形状 ⇒⇒ 必须被抓出来。"""
        text = ("Host *\n"
                "    User xiamingxing\n"
                "Include /path/generated/ssh_config.fleet\n")
        out = self.check({"unit-mac-03": "100.93.88.38"}, config_text=text)
        kinds = [f["kind"] for f in out["findings"]]
        self.assertIn("include-placement", kinds)
        self.assertEqual(out["findings"][0]["severity"], "crit")

    def test_missing_include_is_crit(self):
        text = "Host *\n    User xiamingxing\n"
        out = self.check({}, config_text=text)
        self.assertIn("include-placement", [f["kind"] for f in out["findings"]])

    # ── ② 别名是否真的解析到声明的地址 ────────────────────────────────────
    def test_alias_resolving_to_wrong_host_is_inert(self):
        """解析出的是**字面名**而不是地址 ⇒⇒ 这一段对这台机是死的。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check({}, config_text=text)  # 替身: 全部返回字面名
        inert = [f for f in out["findings"] if f["kind"] == "alias-inert"]
        self.assertTrue(inert, "解析不到声明地址必须报 alias-inert")
        self.assertEqual(inert[0]["severity"], "crit")

    def test_aliases_all_resolving_correctly_is_clean(self):
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text)
        self.assertNotIn("alias-inert", [f["kind"] for f in out["findings"]])

    # ── ② 多候选形状(LAN 优先 / tailnet 回退 / MagicDNS)(2026-12-21 补) ──
    def test_alias_resolving_to_other_declared_candidate_is_not_inert(self):
        """回退到**另一个地址**(LAN↔tailnet)⇒⇒ 不是失效 ⇒⇒ 不得报 crit。"""
        text = 'Include /path/generated/ssh_config.fleet\n'
        out = self.check({'unit-mac-03': '100.93.88.38', 'studio-01': '100.85.78.34',
                          'studio-lan': '100.85.78.34', 'nas': '192.168.31.180',
                          'studio': '100.85.78.34', 'studio-ts': '100.85.78.34',
                          'unit-mini-01': '100.93.88.38',
                          'home-nas-01': '192.168.31.180'},
                         config_text=text)
        self.assertNotIn('alias-inert', [f['kind'] for f in out['findings']])
        self.assertIn('alias-alt-resolved', [n['kind'] for n in out['notes']])

    def test_alias_resolving_to_itself_is_still_inert(self):
        """⚠ 反证: 解析成**字面名** ⇒⇒ 整段没生效 ⇒⇒ 必须仍然报 crit。"""
        text = 'Include /path/generated/ssh_config.fleet\n'
        out = self.check({'unit-mac-03': '100.93.88.38'}, config_text=text)
        inert = [f for f in out['findings'] if f['kind'] == 'alias-inert']
        self.assertTrue(inert, '解析成字面名必须报 alias-inert')
        self.assertEqual(inert[0]['severity'], 'crit')
    # ── ③ known_hosts 缺口(只对**适用**的地址)─────────────────────────────
    def test_tailnet_address_missing_from_known_hosts_is_a_gap(self):
        """100.93.88.38 在 known_hosts 里 ⇒⇒ studio-01 的 100.85.78.34 没登记 ⇒⇒ 真缺口。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        self.assertTrue(gaps)
        self.assertIn("studio-01", gaps[0]["msg"])
        self.assertIn("双向抓键比对", gaps[0]["msg"])

    def test_cross_segment_lan_address_is_not_a_gap(self):
        """192.168.77.202 与本机不同网段 ⇒⇒ 跨网段不通 ⇒⇒ **不适用** ⇒⇒ 不是缺口。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        msg = gaps[0]["msg"] if gaps else ""
        self.assertNotIn("studio-lan", msg, "跨网段的 LAN 地址 ⇒⇒ 不适用 ⇒⇒ 不是缺口")
        self.assertNotIn("192.168.77.202", msg)

    def test_same_segment_but_port_closed_is_not_a_gap(self):
        """与本机同网段但**端口不通** ⇒⇒ 不可达 ⇒⇒ 不适用 ⇒⇒ 不是缺口。

        (现场形状: nas 192.168.31.180 在家网段里, ping 通但 ssh 22 不通
         ⇒⇒ 把它报成「缺口」就是**假缺口** ⇒⇒ 告警面会多一条永远消不掉的噪声。)
        """
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        self.assertNotIn("nas", gaps[0]["msg"] if gaps else "")

    def test_same_segment_and_port_open_is_a_gap(self):
        """同网段**且**端口开着 ⇒⇒ 适用 ⇒⇒ 没登记就是真缺口。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text, prober=lambda a: True)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        self.assertIn("nas", gaps[0]["msg"])

    # ── ③bis tailnet 地址的适用性(2026-12-21 订正: 端口也得探)────────────
    def test_tailnet_address_with_refused_port_is_not_a_gap(self):
        """tailnet 地址但 22 端口**明确拒绝** ⇒⇒ 该机**没有 ssh 入口**
        (台账常写「无 ssh 入口」) ⇒⇒ ssh 报 Connection refused 而不是
        Host key verification failed ⇒⇒ **不是 known_hosts 缺口** ⇒⇒ 假缺口。

        (现场形状: mbp-5-rex / access_name mobile-mac-02 ⇒ 100.67.160.30
         ⇒ 实测 TCP 22 REFUSED(0.00s) ⇒⇒ tailnet 地址一律判「适用」就是假缺口。)
        """
        text = "Include /path/generated/ssh_config.fleet\n"

        def prober(address):
            return address != "100.85.78.34"   # studio-01 的 tailnet 地址: 明确拒绝

        out = self.check(self.all_ok(), config_text=text, prober=prober)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        msg = gaps[0]["msg"] if gaps else ""
        self.assertNotIn("studio-01", msg, "端口明确拒绝 ⇒⇒ 不是缺口 ⇒⇒ 不该报 gap")
        na = [n for n in out.get("known_hosts_na", []) if n.get("alias") == "studio-01"]
        self.assertTrue(na, "端口明确拒绝 ⇒⇒ 应进 known_hosts_na 并写明理由")
        self.assertIn("无 ssh 入口", na[0]["msg"])

    def test_tailnet_address_with_undecidable_probe_is_still_a_gap(self):
        """端口探测**不可判**(超时/网络不可达) ⇒⇒ 保守按**适用**处理
        ⇒⇒ 宁可报一个缺口, 也不要把真缺口藏起来(**读不到 ≠ 没有**)。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text, prober=lambda a: None)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        self.assertTrue(gaps, "探测不可判 ⇒⇒ 保守按适用 ⇒⇒ 仍须报缺口")
        self.assertIn("studio-01", gaps[0]["msg"])

    def test_tailnet_address_with_open_port_is_still_a_gap(self):
        """tailnet 地址且 22 端口开着 ⇒⇒ 适用 ⇒⇒ 没登记仍是真缺口(不许被新判据吞掉)。"""
        text = "Include /path/generated/ssh_config.fleet\n"
        out = self.check(self.all_ok(), config_text=text, prober=lambda a: True)
        gaps = [f for f in out["findings"] if f["kind"] == "known-hosts-gap"]
        self.assertTrue(gaps)
        self.assertIn("studio-01", gaps[0]["msg"])

    # ── ⑤ 读不到 ≠ 没有 ──────────────────────────────────────────────────
    def test_missing_config_is_undecidable_not_clean(self):
        out = scc.check(self.tmp / "nope-config", self.fleet, self.known,
                        self.resolver({}), subnets=self.subnets)
        self.assertEqual(out["status"], "undecidable")
        self.assertTrue(out["reason"])

    def test_missing_fleet_is_undecidable(self):
        out = scc.check(self.config, self.tmp / "nope-fleet", self.known,
                        self.resolver({}), subnets=self.subnets)
        self.assertEqual(out["status"], "undecidable")

    # ── 工具自身不许有破坏性形状 ──────────────────────────────────────────
    def test_tool_never_writes(self):
        body = (REPO / "tools" / "ssh_config_check.py").read_text(encoding="utf-8")
        for forbidden in ("write_text", "unlink", "shutil.rmtree", "open(\"%s\", \"w\""):
            self.assertNotIn(forbidden, body, f"检查工具不许 {forbidden}")

    def test_tool_never_adds_host_keys(self):
        """补键必须走**双向抓键比对**的现场动作 ⇒⇒ 本工具只**报**不**补**。"""
        body = (REPO / "tools" / "ssh_config_check.py").read_text(encoding="utf-8")
        self.assertNotIn(">>", body.replace(">>=", ""))


if __name__ == "__main__":
    unittest.main()
