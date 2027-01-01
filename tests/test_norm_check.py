"""norm_check 的负向测试。

规范校验器最大的风险是"永远通过"——那样等于没有校验。
所以每个用例都**故意构造违规**，断言它确实被抓到。

用 unittest.TestCase 而非模块级函数：`make test` 走 `unittest discover`，
后者不收集 pytest 风格的模块级 test_* 函数，写成函数会让这些用例在 CI 里静默不跑。
"""
from __future__ import annotations

import tempfile
import textwrap
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

from tools import norm_check


HOSTS_OK = """
[[host]]
id = "h1"
status = "active"
[[host]]
id = "gone"
status = "retired"
"""


def _svc(**over) -> str:
    base = {
        "name": "svc-a", "host": "h1", "address": "100.1.2.3", "local_port": 8080,
        "expose": "serve", "protocol": "http", "health_path": "/healthz", "tier": "T1",
        "owner": "UNKNOWN",
    }
    base.update(over)
    lines = []
    for k, v in base.items():
        lines.append(f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}")
    return "[[service]]\n" + "\n".join(lines) + "\n"


class NormCheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _check(self, registry_toml: str, hosts_toml: str = HOSTS_OK):
        r = self.dir / "registry.toml"
        h = self.dir / "hosts.toml"
        r.write_text(textwrap.dedent(registry_toml).lstrip(), encoding="utf-8")
        h.write_text(textwrap.dedent(hosts_toml).lstrip(), encoding="utf-8")
        return norm_check.check(r, h)

    def test_valid_registry_passes(self):
        errors, _ = self._check(_svc())
        self.assertEqual(errors, [])

    def test_missing_required_field_caught(self):
        body = _svc().replace('health_path = "/healthz"\n', "")
        errors, _ = self._check(body)
        self.assertTrue(any("health_path" in e and "缺必需字段" in e for e in errors))

    def test_missing_owner_is_caught(self):
        body = _svc().replace('owner = "UNKNOWN"\n', "")
        errors, _ = self._check(body)
        self.assertTrue(any("owner" in e and "缺必需字段" in e for e in errors))

    def test_illegal_expose_caught(self):
        errors, _ = self._check(_svc(expose="both"))
        self.assertTrue(any("expose" in e and "非法" in e for e in errors))

    def test_illegal_protocol_caught(self):
        errors, _ = self._check(_svc(protocol="gopher"))
        self.assertTrue(any("protocol" in e and "非法" in e for e in errors))

    def test_bad_health_path_caught(self):
        errors, _ = self._check(_svc(health_path="healthz"))
        self.assertTrue(any("必须以 / 开头" in e for e in errors))

    def test_unknown_host_caught(self):
        errors, _ = self._check(_svc(host="nope"))
        self.assertTrue(any("不在 inventory/hosts.toml" in e for e in errors))

    def test_retired_host_caught(self):
        """退役主机不得登记服务——embp2014 就是这么退休的。"""
        errors, _ = self._check(_svc(host="gone"))
        self.assertTrue(any("退役/未登记主机不得登记服务" in e for e in errors))

    def test_duplicate_name_caught(self):
        errors, _ = self._check(_svc() + "\n" + _svc())
        self.assertTrue(any("重复" in e for e in errors))

    def test_empty_registry_caught(self):
        errors, _ = self._check("# 空\n")
        self.assertTrue(any("没有任何 [[service]]" in e for e in errors))

    def test_non_tailnet_address_warns_not_errors(self):
        """非 100.x 的地址是警告（可能要另确认），不是硬失败。"""
        errors, warns = self._check(_svc(address="192.168.1.5"))
        self.assertEqual(errors, [])
        self.assertTrue(any("tailnet 网段" in w for w in warns))

    def test_real_registry_is_compliant(self):
        """仓内真实 registry 必须通过——这是"后续服务按此执行"的基线。"""
        errors, _ = norm_check.check()
        self.assertEqual(errors, [], f"仓内 registry 违规: {errors}")


if __name__ == "__main__":
    unittest.main()
