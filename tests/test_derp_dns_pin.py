"""scripts/sync_derp_dns_pin.sh 的契约测试(纯 hermetic: 不碰真机、不联网)。

背景(2026-12-11 实测, 台账 §0.77): 阿里云 ECS 的内网 DNS(100.100.100.100)落在
100.64.0.0/10 里, 而 Tailscale 把整段 100.64.0.0/10 路由到 tailscale0 ⇒ ⇒ 那台机器
解析不了任何公网域名 ⇒ ⇒ tailscaled 连不上【中枢的 home DERP】(derp.fshwjw.top)
⇒ ⇒ 中枢↔它的 TCP 数据面缺**反向腿** ⇒ ⇒ SSH 探针超时 ⇒ ⇒ 采集面把它报成
「中继路径不可达 / 节点在线但数据面不通」。修法 = 远端 /etc/hosts 钉一行。

指纹(排障时先认它): `tailscale ping` 通但 TCP 不通 —— ping 只走**正向腿**(中枢→对端
home DERP), TCP 需要**反向腿**(对端→中枢 home DERP)⇒ ⇒ 两者同时出现就是这个根因。

本文件锁住的契约:
  ① 主机名**从 config/derp_map.toml 派生** ⇒ 不另抄一份名单(控制台改了只改一处);
  ② --check 只读 ⇒ 绝不写远端;
  ③ --apply 幂等 + 先备份 + 只动**这一行**;
  ④ 远端连不上 ⇒ 判「判不了」(**不算漂移**)⇒ 「读不到 ≠ 没有」;
  ⑤ 钉子与当前公网 IP 不一致 ⇒ 漂移(可刷新)⇒ 不会拿着过期 IP 一直以为修好了。

⚠ 为什么用假 ssh 而不是真机: 这台机器上跑真机版会**真的 SSH 进 8 台云 VPS**,
  还会去解析公网域名 ⇒ 既慢又不 hermetic(断言会依赖"这台机器当时能不能连上")。
  ⇒ ⇒ 用 PATH 里的假 ssh 替身接管, 记录每次调用 ⇒ 断言"问了什么、写了什么"。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "sync_derp_dns_pin.sh"
DERP_MAP = REPO / "config" / "derp_map.toml"

# 假 ssh: 只回答脚本问的三件事(能不能解析 / 现有钉子 / 装钉子), 并把调用记进 ssh.log。
# ⚠ 目标主机靠状态目录里的 "host-<别名>" 标记文件识别 ⇒ ⇒ 不用去猜 ssh 的参数顺序
#   (脚本调 ssh 的形态会变, 识别方式不该跟着变)。
FAKE_SSH = """#!/bin/sh
STATE="$FAKE_SSH_STATE"
all="$*"
printf '%s\\n' "$all" >> "$STATE/ssh.log"
target=""
for arg in "$@"; do
  if [ -f "$STATE/host-$arg" ]; then target="$arg"; break; fi
done
if [ -z "$target" ]; then exit 255; fi
if [ -f "$STATE/unreachable-$target" ]; then exit 255; fi
case "$all" in
  *"getent hosts"*)
      if [ -f "$STATE/resolve-$target" ]; then cat "$STATE/resolve-$target"; fi
      exit 0 ;;
  *"awk -v h="*)
      if [ -f "$STATE/pin-$target" ]; then cat "$STATE/pin-$target"; fi
      exit 0 ;;
  *"sh -s --"*)
      cat > "$STATE/install-$target.sh"
      exit 0 ;;
esac
exit 0
"""


def derived_hostnames() -> list[str]:
    """从 config/derp_map.toml 推出"需要钉的主机名"(与脚本同一条规则)。"""
    import tomllib

    with DERP_MAP.open("rb") as fh:
        data = tomllib.load(fh)
    names: list[str] = []
    for row in data.get("region") or ():
        hostname = row.get("hostname")
        if not isinstance(hostname, str) or not hostname:
            continue
        if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", hostname):
            continue
        if hostname not in names:
            names.append(hostname)
    return names


class DerpDnsPinScriptTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        bindir = self.state / "bin"
        bindir.mkdir()
        fake = bindir / "ssh"
        fake.write_text(FAKE_SSH, encoding="utf-8")
        fake.chmod(0o755)
        self.env = dict(os.environ)
        self.env["PATH"] = f"{bindir}:{self.env['PATH']}"
        self.env["FAKE_SSH_STATE"] = str(self.state)

    def tearDown(self):
        self._tmp.cleanup()

    # ---- 夹具助手 ----
    def _mark_host(self, alias: str) -> None:
        (self.state / f"host-{alias}").write_text("", encoding="utf-8")

    def _set_resolution(self, alias: str, text: str) -> None:
        (self.state / f"resolve-{alias}").write_text(text, encoding="utf-8")

    def _set_pin(self, alias: str, text: str) -> None:
        (self.state / f"pin-{alias}").write_text(text, encoding="utf-8")

    def _set_unreachable(self, alias: str) -> None:
        (self.state / f"unreachable-{alias}").write_text("", encoding="utf-8")

    def _install_script(self, alias: str) -> str | None:
        path = self.state / f"install-{alias}.sh"
        return path.read_text(encoding="utf-8") if path.exists() else None

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return _run_guard.run([str(SCRIPT), *args], capture_output=True, text=True,
                              env=self.env, cwd=str(REPO), timeout=180)

    # ---- 用例 ----
    def test_script_exists_executable_and_is_valid_bash(self):
        self.assertTrue(SCRIPT.is_file(), f"{SCRIPT} 不在仓库里")
        self.assertTrue(os.access(SCRIPT, os.X_OK), f"{SCRIPT} 不可执行")
        proc = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")

    def test_hostname_list_is_derived_from_derp_map_toml(self):
        """主机名必须来自 config/derp_map.toml ⇒ 不另抄一份名单。"""
        expected = derived_hostnames()
        self.assertTrue(expected, "derp_map.toml 里应当至少有一个按域名解析的 region")
        self._mark_host("tencent-sv")
        self._set_unreachable("tencent-sv")
        proc = self._run("--check", "--host", "tencent-sv")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        m = re.search(r"需要可达的主机名\(派生自 config/derp_map\.toml\): (.*)", proc.stdout)
        self.assertIsNotNone(m, f"输出里没有主机名清单行:\n{proc.stdout}")
        listed = m.group(1).split()
        self.assertEqual(sorted(listed), sorted(expected),
                         "清单里的主机名必须与 derp_map.toml 派生出来的一致")

    def test_check_mode_never_writes_to_the_remote_host(self):
        """--check 只读 ⇒ 远端一个字节都不许动。"""
        self._mark_host("aly")
        proc = self._run("--check", "--host", "aly")
        self.assertEqual(proc.returncode, 1, "解析不了 ⇒ --check 必须报漂移(退出码 1)")
        self.assertIn("需装 hosts 钉子", proc.stdout)
        self.assertIsNone(self._install_script("aly"), "--check 模式下不许下发安装脚本")
        log = (self.state / "ssh.log").read_text(encoding="utf-8")
        self.assertNotIn("sh -s --", log, "--check 模式下不许调用写操作")

    def test_apply_installs_the_pin_and_keeps_a_backup(self):
        self._mark_host("aly")
        proc = self._run("--apply", "--host", "aly", "--ip", "derp.fshwjw.top=203.0.113.9")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("已装钉子", proc.stdout)
        body = self._install_script("aly")
        self.assertIsNotNone(body, "必须真的下发安装脚本")
        self.assertIn("cp -p /etc/hosts", body, "写之前必须备份 /etc/hosts")
        self.assertIn('ip="$2"', body, "钉的 IP 必须从参数位取(不写死在脚本正文里)")
        self.assertIn("awk -v h=", body, "替换必须按字段精确比较(别把点号当通配符)")
        log = (self.state / "ssh.log").read_text(encoding="utf-8")
        self.assertIn("203.0.113.9", log, "下发的调用必须带上钉的 IP")
        self.assertIn("derp.fshwjw.top", log, "下发的调用必须带上主机名")

    def test_apply_is_a_noop_when_the_host_already_resolves(self):
        self._mark_host("aly")
        self._set_resolution("aly", "43.142.115.242 derp.fshwjw.top\n")
        proc = self._run("--apply", "--host", "aly", "--ip", "derp.fshwjw.top=203.0.113.9")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("可解析", proc.stdout)
        self.assertIsNone(self._install_script("aly"), "已经能解析 ⇒ 不许再动远端")

    def test_stale_pin_is_drift_and_gets_refreshed(self):
        """DERP 换 IP ⇒ 旧钉子会过期 ⇒ 必须被当成漂移抓到(而不是一直以为修好了)。"""
        self._mark_host("aly")
        self._set_resolution("aly", "198.51.100.7 derp.fshwjw.top\n")
        self._set_pin("aly", "198.51.100.7 derp.fshwjw.top\n")
        proc = self._run("--check", "--host", "aly", "--ip", "derp.fshwjw.top=203.0.113.9")
        self.assertEqual(proc.returncode, 1, "钉子过期 ⇒ 必须报漂移")
        self.assertIn("钉子过期", proc.stdout)

        proc = self._run("--apply", "--host", "aly", "--ip", "derp.fshwjw.top=203.0.113.9")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        body = self._install_script("aly")
        self.assertIsNotNone(body)
        log = (self.state / "ssh.log").read_text(encoding="utf-8")
        self.assertIn("203.0.113.9", log, "必须刷成当前公网 IP")

    def test_unreachable_host_is_judged_unknown_not_missing(self):
        """「读不到 ≠ 没有」⇒ 连不上 ⇒ 判不了 ⇒ **不算漂移**(不许报成"缺钉子")。"""
        self._mark_host("aly")
        self._set_unreachable("aly")
        proc = self._run("--check", "--host", "aly")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("判不了", proc.stdout)
        self.assertNotIn("需装 hosts 钉子", proc.stdout)

    def test_the_root_cause_is_recorded_in_the_script_header(self):
        """根因必须写在脚本里 ⇒ 下一个人不用重新挖一遍(台账 §0.77 的同一要求)。"""
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("100.64.0.0/10", body, "必须写清是 tailnet 路由吞掉了内网 DNS")
        self.assertIn("反向腿", body, "必须写清 ping 通但 TCP 不通的方向指纹")


if __name__ == "__main__":
    unittest.main()
