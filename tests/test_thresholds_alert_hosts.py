"""config/thresholds.toml 的告警白名单与 inventory/hosts.toml 的对齐守卫。

背景(2026-12-05 最终评审 I-1): `[ts_gui_only].alert_hosts` 写的是 `unit-mac-01`,
但那是那台机的 **access_name** —— 它的 **host id** 是 `studio-01`。采集器判定
(`tools/collect.py` 的 breaches()) 传的是 host id ⇒ `unit-mac-01` 这一项**永远匹配不到
任何主机** ⇒ 那台机器的 ts_gui_only=1 会被采到、会在面板显示, 但**永远不产生告警**。
计划 §0 S8 / 手册 §3.4 反复强调的"同一类风险至少两台(unit-mac-01、unit-mac-04)"里,
有一台是死条目。

⚠ 更糟的是: 当时的测试也用 `unit-mac-01` 这个**台账里不存在的 id** 调 breaches(),
于是测试永远绿 —— 提供的是**假保证**。

⇒ 这条守卫把口径钉死: **alert_hosts 一律按 inventory/hosts.toml 的 host id 取值**
(不是 access_name、不是别名)。任何白名单项在台账里查不到 ⇒ 立即报错。
"""
import pathlib
import re
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
THRESHOLDS = ROOT / "config" / "thresholds.toml"
INVENTORY = ROOT / "inventory" / "hosts.toml"
DOCS = ROOT / "docs"

# 计划点名的两台同类风险机(用的是**机器俗称**, 对应台账里的 access_name)。
TS_GUI_ONLY_ACCESS_NAMES = ("unit-mac-01", "unit-mac-04")

# 文档里的 alert_hosts 字面量(手册/计划/ADR 都是操作员面向的产物)。
_DOC_ALERT_HOSTS_RE = re.compile(r"alert_hosts\s*=\s*\[([^\]\n]*)\]")


def load_thresholds() -> dict:
    return tomllib.loads(THRESHOLDS.read_text())


def load_hosts() -> list:
    return tomllib.loads(INVENTORY.read_text()).get("host") or []


class AlertHostsMatchInventoryTests(unittest.TestCase):
    """每个组的 alert_hosts 必须是台账里真实存在的 host id。"""

    @classmethod
    def setUpClass(cls):
        cls.raw = load_thresholds()
        cls.hosts = load_hosts()
        cls.ids = {h.get("id") for h in cls.hosts}
        cls.roles = {h.get("role") for h in cls.hosts}

    def test_inventory_has_host_ids(self):
        """台账读得到才有意义(读不到时下面所有断言都会是假绿)。"""
        self.assertTrue(self.ids, "inventory/hosts.toml 里没有 host 条目")

    def test_every_alert_host_is_a_real_host_id(self):
        checked = 0
        for group, body in self.raw.items():
            if not isinstance(body, dict):
                continue
            hosts = body.get("alert_hosts")
            if hosts is None:
                continue
            for host in hosts:
                checked += 1
                with self.subTest(group=group, host=host):
                    self.assertIn(
                        host, self.ids,
                        f"[{group}].alert_hosts 里的 {host!r} 不是 inventory/hosts.toml 里"
                        f"真实存在的 host id ⇒ 采集器永远匹配不到它(告警是死条目)。"
                        f"口径: 一律按 host id 取值, 不是 access_name。")
        self.assertGreater(checked, 0, "thresholds.toml 里一个 alert_hosts 都没有 —— 守卫空转")

    def test_every_alert_role_is_a_real_role(self):
        """同类守卫: alert_roles 按 role 取值, 也必须在台账里存在。"""
        checked = 0
        for group, body in self.raw.items():
            if not isinstance(body, dict):
                continue
            roles = body.get("alert_roles")
            if roles is None:
                continue
            for role in roles:
                checked += 1
                with self.subTest(group=group, role=role):
                    self.assertIn(
                        role, self.roles,
                        f"[{group}].alert_roles 里的 {role!r} 不是台账里真实存在的 role")
        self.assertGreater(checked, 0, "thresholds.toml 里一个 alert_roles 都没有 —— 守卫空转")

    def test_ts_gui_only_covers_the_two_named_risk_machines(self):
        """计划点名的两台(unit-mac-01、unit-mac-04)必须都在告警白名单里。

        按 **access_name** 找机器、再取它的 **host id** 去核对 ——
        这样"写错了 id"与"漏了一台"两种错都会被抓住。
        """
        by_access = {h.get("access_name"): h.get("id") for h in self.hosts}
        allow = self.raw["ts_gui_only"]["alert_hosts"]
        for access in TS_GUI_ONLY_ACCESS_NAMES:
            with self.subTest(access_name=access):
                self.assertIn(access, by_access,
                              f"台账里没有 access_name={access!r} 的机器")
                self.assertIn(by_access[access], allow,
                              f"{access}(host id={by_access[access]}) 不在 "
                              f"[ts_gui_only].alert_hosts 里 ⇒ 这台机器的风险永远不告警")


class DocsAlertHostsMatchInventoryTests(unittest.TestCase):
    """docs/ 里的 alert_hosts 字面量同样必须按 host id 取值。

    背景(2026-12-05 scoped re-review I-1): `config/thresholds.toml` 已经改成
    `["studio-01", "unit-mac-04"]`, 但手册 docs/RUNBOOK-unit-mac-04-recovery.md
    里仍写着 `["unit-mac-01", ...]` —— 两处**自相矛盾**, 而手册是操作员面向的产物:
    照手册改回去就把死条目告警装回来。⇒ 文档侧也得有守卫(之前没有, 只能靠人读)。
    """

    @classmethod
    def setUpClass(cls):
        cls.hosts = load_hosts()
        cls.ids = {h.get("id") for h in cls.hosts}
        cls.docs = sorted(DOCS.rglob("*.md"))

    def test_docs_are_readable(self):
        """扫得到文档才有意义(扫不到时下面所有断言都会是假绿)。"""
        self.assertTrue(self.ids, "inventory/hosts.toml 里没有 host 条目")
        self.assertTrue(self.docs, "扫不到 docs/ 下的任何 .md —— 守卫空转")

    def test_every_doc_alert_host_is_a_real_host_id(self):
        checked = 0
        for path in self.docs:
            text = path.read_text(encoding="utf-8")
            for match in _DOC_ALERT_HOSTS_RE.finditer(text):
                for host in re.findall(r"[\"']([^\"']+)[\"']", match.group(1)):
                    checked += 1
                    with self.subTest(doc=path.name, host=host):
                        self.assertIn(
                            host, self.ids,
                            f"{path.name} 里的 alert_hosts 含 {host!r}, 它不是 "
                            f"inventory/hosts.toml 里真实存在的 host id ⇒ 照文档改会把"
                            f"永远匹配不到的告警装回来。口径: 一律按 host id 取值, "
                            f"不是 access_name(unit-mac-01 那台机的 id 是 studio-01)。")
        self.assertGreater(checked, 0, "docs/ 里一个 alert_hosts 字面量都没有 —— 守卫空转")


if __name__ == "__main__":
    unittest.main()
