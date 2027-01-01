"""volume_resolve.py 的合同测试 —— **外置卷角色的唯一解析口**（hermetic）

⚠⚠⚥⚠▣ **⚠ 为什么这组测试要存在**（⚠ 2026-11-10 实测）——
⚠ 舰队此前靠**卷名**互相指认，而名字已经不是身份（mini 的 `/Volumes/Model` 是 1 TB SSD、
⚠ MBP 的同名卷是 2 TB PCIe ⇒ 同名不同物同时存在）⇒ ⇒ 而 2026-11-10 那次
⚠ `/Volumes/Lex` ⇒ `/Volumes/Data` 的原地改名**当场证明了「写死卷名就断」**。

⚠ **三种结局不许折成一个**（⚠ 这是本组测试最核心的一条）：
| 退出码 | ⚠ 含义 |
|---|---|
| ⚠ 0 | ⚠ 解析到了 |
| ⚠ 2 | ⚠ **不可判**（⚠ 台账读不到 / 本机不在册 / 角色未登记） |
| ⚠ 3 | ⚠ **在册但此刻不可用**（⚠ 没挂载 / 挂的是另一块盘） |

⚠ **hermetic**：⚠ 夹具自带**假台账**（⚠ 临时目录里的 hosts.toml）⇒ ⇒ **不连任何机器**、
⚠ **不碰任何真实卷** ⇒ ⇒ 在 CI 上也能跑。
"""
import importlib.util
import os
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "volume_resolve", REPO / "tools" / "volume_resolve.py")
vr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vr)

TOML_TEMPLATE = """
[[host]]
id = "control-01"
aliases = ["mini"]
role = "worker"
tier = "T1"
zone = "home"
os = "macos"
status = "active"
reach = "tailnet"
tailnet_ip = "100.64.110.118"

[[volume]]
id = "control-01-models"
host = "control-01"
role = "models"
uuid = "UUID-A"
mount = "{models_mount}"
protocol = "USB"
size_bytes = 1000
state = "mounted"
purpose = "模型主库"

[[volume]]
id = "control-01-weights"
host = "control-01"
role = "weights"
uuid = "UUID-B"
mount = "{weights_mount}"
protocol = "USB"
size_bytes = 2000
state = "mounted"
purpose = "权重"
deps = [
  {{kind = "symlink", path = "~/.local/share/magpie-webdav", expect_target = "{{mount}}/magpie-webdav"}},
]

[[volume]]
id = "infer-01-models"
host = "infer-01"
role = "models"
uuid = "UUID-C"
mount = "/Volumes/Model"
protocol = "PCI-Express"
size_bytes = 2000
state = "mounted"
purpose = "MBP 的同名不同物"
"""


def write_fleet(base: Path, models_mount: str, weights_mount: str) -> Path:
    (base / "inventory").mkdir(parents=True, exist_ok=True)
    (base / "inventory" / "hosts.toml").write_text(
        TOML_TEMPLATE.format(models_mount=models_mount, weights_mount=weights_mount),
        encoding="utf-8")
    return base


class ResolverBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.fleet = write_fleet(self.base / "fleet",
                                 str(self.base / "vol-model"),
                                 str(self.base / "vol-data"))
        (self.base / "vol-model").mkdir()
        (self.base / "vol-data").mkdir()
        self._env = dict(os.environ)
        os.environ["FLEET_OPS_DIR"] = str(self.fleet)
        os.environ["FLEET_OPS_HOST"] = "control-01"
        # ⚠ 默认不核 UUID（⚠ 假台账的 UUID 与真机无关）
        self._orig_diskutil = vr._diskutil_uuid
        # ⚠ 假 diskutil：⚠ 按挂载点回放对应的 UUID（⚠ 假台账的 UUID 与真机无关）
        vr._diskutil_uuid = self._fake_diskutil

    def _fake_diskutil(self, mount: str):
        if mount.endswith("vol-model"):
            return "UUID-A", ""
        if mount.endswith("vol-data") or mount.endswith("vol-renamed"):
            return "UUID-B", ""
        return "UUID-Z", ""

    def tearDown(self):
        vr._diskutil_uuid = self._orig_diskutil
        os.environ.clear()
        os.environ.update(self._env)
        self.tmp.cleanup()


class ResolveContract(ResolverBase):
    def test_a_registered_role_resolves_to_its_mount(self):
        mount, err, detail = vr.resolve("models", self.fleet)
        self.assertEqual(err, "")
        self.assertEqual(mount, str(self.base / "vol-model"))
        self.assertEqual(detail["uuid"], "UUID-A")

    def test_the_resolver_reads_the_ledger_not_a_copy(self):
        """⚠⚠⚥ **⚠ 台账改了 ⇒ 解析结果跟着变**（⚠ 不许脚本里再存一份卷名）。"""
        self.fleet = write_fleet(self.base / "fleet2",
                                 str(self.base / "vol-model"),
                                 str(self.base / "vol-renamed"))
        (self.base / "vol-renamed").mkdir()
        mount, _err, _detail = vr.resolve("weights", self.fleet)
        self.assertEqual(mount, str(self.base / "vol-renamed"))

    def test_an_unregistered_role_is_unjudgeable_not_missing(self):
        """⚠⚠⚥ **⚠ 台账没登记 ≠ 台账腐** —— ⇒ **不可判**（⚠ 退出码 2），⚠ 不是「没有这块盘」。"""
        mount, err, detail = vr.resolve("nosuchrole", self.fleet)
        self.assertIsNone(mount)
        self.assertIn("未登记", err)
        self.assertFalse(detail["unavailable"])

    def test_a_machine_outside_the_ledger_is_unjudgeable(self):
        """⚠⚠⚥ **⚠ 本机不在册 ⇒ ⇒ 不可判**（⚠ 绝不拿别的机器的挂载点顶上）。"""
        os.environ["FLEET_OPS_HOST"] = "some-other-box"
        mount, err, _detail = vr.resolve("models", self.fleet)
        self.assertIsNone(mount)
        self.assertIn("不可判", err)

    def test_a_missing_fleet_ops_repo_is_unjudgeable(self):
        mount, err, _detail = vr.resolve("models", str(self.base / "nope"))
        self.assertIsNone(mount)
        self.assertIn("不可判", err)

    def test_a_registered_but_unmounted_volume_is_unavailable_not_unjudgeable(self):
        """⚠⚠⚥ **⚠ 在册但此刻没挂** ⇒ ⇒ 退出码 **3**（⚠ 与「不可判」不许折）。"""
        (self.base / "vol-data").rmdir()
        mount, err, detail = vr.resolve("weights", self.fleet)
        self.assertIsNone(mount)
        self.assertTrue(detail["unavailable"])
        self.assertIn("没插/没挂", err)

    def test_a_mount_point_holding_another_disk_is_unavailable(self):
        """⚠⚠⚥ **⚠ 挂载点上【是另一块盘】** ⇒ ⇒ 退出码 **3**（⚠ 这是真冲突，不是「读不到」）。"""
        vr._diskutil_uuid = lambda mount: ("UUID-Z", "")
        mount, err, detail = vr.resolve("weights", self.fleet)
        self.assertIsNone(mount)
        self.assertTrue(detail["unavailable"])
        self.assertIn("另一块盘", err)

    def test_an_unreadable_uuid_is_not_a_mismatch(self):
        """⚠⚠⚥ **⚠ 读不到 ≠ 坏了** —— diskutil 读不出 UUID ⇒ ⇒ **不许**判成「挂错盘」。"""
        vr._diskutil_uuid = lambda mount: (None, "diskutil 超时（⚠ 不可判）")
        mount, err, detail = vr.resolve("weights", self.fleet)
        self.assertEqual(mount, str(self.base / "vol-data"))
        self.assertEqual(err, "")
        self.assertFalse(detail.get("uuid_verified", False))


class ExitCodeContract(ResolverBase):
    def _run(self, argv):
        import subprocess
        return subprocess.run([sys.executable, str(REPO / "tools" / "volume_resolve.py")] + argv,
                              capture_output=True, text=True,
                              env=dict(os.environ, FLEET_OPS_DIR=str(self.fleet),
                                       FLEET_OPS_HOST="control-01"))

    def test_exit_0_when_resolved(self):
        r = self._run(["models"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), str(self.base / "vol-model"))

    def test_exit_2_when_unjudgeable(self):
        r = self._run(["nosuchrole"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("不可判", r.stderr)

    def test_exit_3_when_unavailable(self):
        (self.base / "vol-data").rmdir()
        r = self._run(["weights"])
        self.assertEqual(r.returncode, 3)

    def test_json_output_carries_the_state(self):
        r = self._run(["--json", "models"])
        self.assertEqual(r.returncode, 0)
        import json
        doc = json.loads(r.stdout)
        self.assertEqual(doc["state"], "resolved")
        self.assertEqual(doc["host"], "control-01")


class LedgerContract(unittest.TestCase):
    """⚠ 真实台账本身（⚠ 用仓内那份，⚠ 不是夹具）。"""

    def test_the_real_ledger_validates(self):
        sys.path.insert(0, str(REPO / "tools"))
        from fleetlib import load_inventory, load_volumes, validate_volumes
        self.assertEqual(validate_volumes(load_inventory(), load_volumes()), [])

    def test_internal_system_volume_is_valid(self):
        sys.path.insert(0, str(REPO / "tools"))
        from fleetlib import validate_volumes
        hosts = [{"id": "infer-01"}]
        volumes = [{
            "id": "internal-data",
            "host": "infer-01",
            "role": "weights",
            "uuid": "A",
            "mount": "/System/Volumes/Data",
            "protocol": "internal",
        }]
        self.assertEqual(validate_volumes(hosts, volumes), [])

    def test_every_registered_volume_has_a_uuid(self):
        """⚠⚠⚥ **⚠ 身份就是 UUID** —— 没有 UUID 的卷不许进台账（⚠ 校验器会拦）。"""
        sys.path.insert(0, str(REPO / "tools"))
        from fleetlib import load_volumes
        for vol in load_volumes():
            self.assertTrue(str(vol.get("uuid") or "").strip(),
                            "卷 %s 没有 uuid" % vol.get("id"))

    def test_no_dependency_hardcodes_a_volume_name(self):
        """⚠⚠⚥ **⚠ 依赖面里不许写死卷名** —— ⇒ ⇒ 必须用 `{mount}` 占位或 `rel`。"""
        sys.path.insert(0, str(REPO / "tools"))
        from fleetlib import load_volumes
        for vol in load_volumes():
            for dep in vol.get("deps") or []:
                for field in ("expect_target", "expect_contains"):
                    value = str(dep.get(field) or "")
                    if not value:
                        continue
                    self.assertIn("{mount}", value,
                                  "依赖 %s 的 %s 写死了卷名：%s"
                                  % (vol.get("id"), field, value))
                path = str(dep.get("path") or "")
                if path.startswith("/Volumes/"):
                    self.fail("依赖 %s 的 path 写死了卷名：%s" % (vol.get("id"), path))

    def test_the_projection_is_in_sync(self):
        """⚠ 投影必须与真源同步（⚠ `make check` 是那道闸）。"""
        import subprocess
        r = subprocess.run([sys.executable, str(REPO / "tools" / "inventory_gen.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
