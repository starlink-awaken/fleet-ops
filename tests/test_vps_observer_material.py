"""VPS 观察者本地材料的生成器(2026-12-10, 台账 §0.43)。

背景:
  · bwg2 此前**不在**采集器的 VPS_OBSERVER_TARGETS 里 ⇒ ⇒ 它走通用 alias 通道
    ⇒ ⇒ 自 2026-12-01 起连续失败 1335 次(台账 §0.40 §四)。补进表需要三样本地材料:
    身份私钥 / 钉死主机的 known_hosts / 观察者配置 JSON。
  · ⚠ 采集器对这三样东西有**硬校验**(collect.py 的 _load_fixed_observer_profile):
    known_hosts 必须**只有一行**且指纹必须与观察者表里钉的一致 ⇒ ⇒ 手写容易踩坑,
    而踩了的表现是 `profile_invalid` ⇒ ⇒ 采集器拒收 ⇒ ⇒ 机器「采不到」。

契约(本用例集逐条钉住):
  ① **fail-closed**: 钉的指纹与 known_hosts 里的公钥**对不上** ⇒ ⇒ 拒绝生成
    (⇒ ⇒ 这就是「不是 TOFU」的机器保证)。
  ② 生成出来的材料必须**能被采集器自己的校验器接受** ⇒ ⇒ 本用例直接把
    collect._load_fixed_observer_profile 当**裁判** ⇒ ⇒ 材料与采集器不会各说各话。
  ③ 幂等: 重复生成不换身份私钥(远端已装的那把公钥不能失效)。

用例 hermetic: 只在临时 HOME 里跑; 真机材料由运维在中枢上执行(见台账 §0.43)。
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import collect  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "vps_observer_material.py"

# 一对**自洽**的测试材料: 公钥与它的 SHA256 指纹(不是生产 bwg2 的那对)
TEST_KEY = "AAAAC3NzaC1lZDI1NTE5AAAAIIhoTO1xYx9rn6dNBGZuWm55UY7OjNC5n4r12e39K84N"
TEST_FP = "R7Or4xryMs3Kl86jqGSDiQBidUQERZZ9LdLvw6X3UrE"
WRONG_FP = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def temp_home() -> Path:
    """采集器要求材料路径是**规范绝对路径**⇒ ⇒ 临时目录也必须 resolve 过。"""
    home = Path(tempfile.mkdtemp()).resolve()
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    return home


def make_known_hosts(path: Path, host: str = "bwg2", key: str = TEST_KEY) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{host} ssh-ed25519 {key}\n", encoding="utf-8")


def run_tool(home: Path, *args: str):
    env = dict(os.environ)
    env["HOME"] = str(home)
    return subprocess.run([sys.executable, str(TOOL), *args],
                          capture_output=True, text=True, env=env)


class FailClosed(unittest.TestCase):
    """① 指纹对不上 ⇒ ⇒ 拒绝生成。"""

    def test_wrong_fingerprint_refused(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", WRONG_FP,
                           "--known-hosts", str(kh))
            self.assertNotEqual(out.returncode, 0)
            self.assertIn("指纹对不上", out.stdout + out.stderr)
            self.assertFalse((home / ".ssh" / "work-agent-observers").exists(),
                             "被拒绝时不该留下任何材料")

    def test_bad_fingerprint_format_refused(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", "tooshort",
                           "--known-hosts", str(kh))
            self.assertNotEqual(out.returncode, 0)

    def test_missing_known_host_refused(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh, host="someother")
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP,
                           "--known-hosts", str(kh))
            self.assertNotEqual(out.returncode, 0)


class MaterialSatisfiesCollector(unittest.TestCase):
    """② 生成物必须被采集器自己的校验器接受。"""

    def test_collector_accepts_generated_material(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP,
                           "--known-hosts", str(kh))
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)

            profile = home / ".local" / "state" / "fleet-ops" / "vps-bwg2-observer-profile.json"
            self.assertTrue(profile.exists())
            data = json.loads(profile.read_text(encoding="utf-8"))
            self.assertEqual(set(data), {"collector", "user", "identity_file", "known_hosts_file"})
            self.assertEqual(data["collector"], "unit-mac-03")
            self.assertEqual(data["user"], "fleet-vps-observer")

            # 钉死用的 known_hosts 必须**只有一行**
            lines = Path(data["known_hosts_file"]).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].startswith("bwg2-observer ssh-ed25519 "))

            # 裁判: 采集器自己的校验器
            profile_obj = collect._load_fixed_observer_profile(
                profile, user="fleet-vps-observer", alias="bwg2-observer",
                key_name="id_ed25519_fleet_vps_bwg2", fingerprint=TEST_FP)
            self.assertIn("host_key_line", profile_obj)

    def test_collector_rejects_wrong_fingerprint(self):
        """同一份材料, 指纹钉错 ⇒ ⇒ 采集器当场拒收 ⇒ ⇒ 这就是 fail-closed 的意义。"""
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP,
                     "--known-hosts", str(kh))
            profile = home / ".local" / "state" / "fleet-ops" / "vps-bwg2-observer-profile.json"
            with self.assertRaises(ValueError):
                collect._load_fixed_observer_profile(
                    profile, user="fleet-vps-observer", alias="bwg2-observer",
                    key_name="id_ed25519_fleet_vps_bwg2", fingerprint=WRONG_FP)


class Idempotent(unittest.TestCase):
    """③ 重复生成不换身份私钥。"""

    def test_identity_stable(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP, "--known-hosts", str(kh))
            ident = home / ".ssh" / "work-agent-observers" / "id_ed25519_fleet_vps_bwg2"
            first = ident.read_bytes()
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP,
                           "--known-hosts", str(kh))
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(ident.read_bytes(), first, "重复生成把身份私钥换了 ⇒ ⇒ 远端公钥会失效")


class DryRun(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as _tmp:
            home = temp_home()
            kh = home / ".ssh" / "known_hosts"
            make_known_hosts(kh)
            out = run_tool(home, "--host-id", "bwg2", "--fingerprint", TEST_FP,
                           "--known-hosts", str(kh), "--dry-run")
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            data = json.loads(out.stdout)
            self.assertTrue(data["fingerprint_verified"])
            self.assertFalse((home / ".ssh" / "work-agent-observers").exists())


if __name__ == "__main__":
    unittest.main()
