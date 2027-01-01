"""清单同步的**门禁 + 源契约**(2026-12-10, 台账 §0.42 §七 / §0.47 / §0.70)。

背景:
  · §0.36 事故: 清单同步(不经过 git / CI)把云区 VPS 的 reach 改成 tailnet ⇒ ⇒ 中枢
    采集器的固定观察者路径**直接拒收** ⇒ ⇒ 7 台同时 noaccess ⇒ ⇒ 域级键却喊「网段断电」
    ⇒ ⇒ 喊错方向。
  · §0.42 把「清单先行、代码未到」做成了**可判定**的门禁工具
    (tools/inventory_sync_preflight.py, 退出码 0 放行 / 1 阻断 / 2 不可判),
    但当时**没有调用点** —— 同步脚本还没进主线。
  · §0.47: 同步脚本进了 `origin/main` ⇒ ⇒ 用户裁决「调用点由我改对方的脚本接上」
    ⇒ ⇒ 本文件钉住这个调用点的行为。
  · ⚠⚠⚥ §0.70 事故(2026-12-10 23:4x 实测): 同步脚本的**源是源机工作区那份**
    (`cat $SRC_REPO/inventory/hosts.toml`)⇒ ⇒ 而源机工作区当时在一条**分叉**的本地 main 上
    (ahead 7 / behind 49)⇒ ⇒ 它比 origin/main **旧 49 个提交**⇒ ⇒ 每 5 分钟把中枢的
    inventory/hosts.toml **拖回旧版本** ⇒ ⇒ PR #37 的「mbp-5-rex 改 unregistered」在中枢
    **从未生效**(现场 3 处 unregistered vs origin/main 5 处)⇒ ⇒ 「清单修复进了仓却没进生产」。
    ⇒ ⇒ 所以**源必须是过了 CI 的那一份**(origin/main), 且不许回退、派生工件不许来自工作区。

契约(本文件逐条钉住):
  ① **门禁在写入之前**: 门禁必须跑在第一次写清单 **之前** ⇒ ⇒ 不合约的清单永远不落盘。
  ② **阻断 ⇒ 拒绝同步**: preflight 退出码 1 ⇒ ⇒ 不写 ⇒ ⇒ 非零退出 ⇒ ⇒ 日志 [BLOCK]。
  ③ **不可判 ⇒ 也拒绝**(fail-closed): 退出码 2 ⇒ ⇒ 不写 ⇒ ⇒ 日志点名「不可判」。
  ④ **门禁工具缺失 ⇒ 拒绝**(fail-closed): 「读不到 ≠ 没有」⇒ ⇒ 宁可清单不更新。
  ⑤ **判的是目标机那份采集器**: --collector 必须指向**本机**(目标机)的 collect.py,
     不是源机的 ⇒ ⇒ 因为要判「这份清单配目标机**现有**的采集器行不行」。
  ⑥ **源必须是 origin/main**: 候选清单只能取 `git show origin/main:inventory/hosts.toml`
     ⇒ ⇒ 任何读源机**工作区**的形状都必须失败(ssh 替身对此刻意失败 ⇒ ⇒ 由机器强制)。
  ⑦ **不许回退**: 中枢 HEAD 必须在源机 origin/main 的**祖先链**上 ⇒ ⇒ 否则拒绝同步。
  ⑧ **派生工件由本机重生成**: `generated/` 不许 rsync 源机工作区的旧产物 ⇒ ⇒
     必须由本机 `tools/inventory_gen.py --write` 从刚同步进来的清单重生成。
  ⑨ **生成器不可用 ⇒ 写入前就拒绝**; **生成失败 ⇒ 回滚清单** ⇒ ⇒ 绝不留下「清单新、工件旧」。
  ⑩ 端到端: 拿**真**门禁工具跑**真**脚本 ⇒ ⇒ §0.36 那个形状的清单 ⇒ ⇒ 必须被拒。

用例 hermetic: 全部在临时目录里跑, ssh / rsync / python3 都被替身接管 ⇒ ⇒
不连任何真机、不读任何真机状态; 真机行为只在门禁合入中枢后由 cron 跑。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "sync-fleet-inventory.sh"
PREFLIGHT = REPO / "tools" / "inventory_sync_preflight.py"

SSH_STUB = """#!/bin/sh
# 替身: ① 可达性探测(最后参数是 true)⇒ ⇒ 退出 0;
#        ② 取候选清单(`git ... show origin/main:inventory/hosts.toml`)⇒ ⇒ 打印文件;
#        ③ 防回退祖先链判定(`git ... merge-base --is-ancestor`)⇒ ⇒ 退出 0(或 STUB_ANCESTOR_RC);
#        ④ ⚠ **源机工作区形状(`cat <repo>/inventory/hosts.toml`)一律失败** ⇒ ⇒
#           脚本若还在读工作区 ⇒ ⇒ 必然拿不到候选 ⇒ ⇒ 必然拒绝同步 ⇒ ⇒
#           「源必须是 git 里那一份」这条由替身**强制**, 不靠自觉。
# STUB_SSH_FAIL=all ⇒ ⇒ 一律失败(源机整体不可达); =candidate/cat ⇒ ⇒ 只有取清单那一步失败。
[ -n "${STUB_SSH_LOG:-}" ] && echo "ARGS: $*" >> "$STUB_SSH_LOG"
case "${STUB_SSH_FAIL:-}" in
  all) exit 1 ;;
esac
for a in "$@"; do
  case "$a" in
    *"show origin/main:inventory/hosts.toml")
      if [ "${STUB_SSH_FAIL:-}" = "candidate" ] || [ "${STUB_SSH_FAIL:-}" = "cat" ]; then exit 1; fi
      exec /bin/cat "$STUB_CANDIDATE" ;;
    *"merge-base --is-ancestor"*)
      echo "${STUB_SRC_SHA:-0000000000000000000000000000000000000000}"
      exit "${STUB_ANCESTOR_RC:-0}" ;;
    *"cat "*)
      # ⚠ 工作区形状: 刻意失败 ⇒ ⇒ 证明脚本不再从工作区取清单。
      exit 1 ;;
  esac
done
exit 0
"""

RSYNC_STUB = """#!/bin/sh
# 替身: 记录调用, 证明「有没有真的 rsync 源机工作区」。
echo "$@" >> "$STUB_RSYNC_LOG"
exit 0
"""

PY_STUB = """#!/bin/sh
# 替身: ① `-c 'import tomllib'` ⇒ ⇒ 探测通过;
#        ② `-B <preflight>` ⇒ ⇒ 按约定退出码退出;
#        ③ `-B tools/inventory_gen.py --write` ⇒ ⇒ 记一个 marker(证明生成器被调用过)后退出。
case "${1:-}" in
  -c) exit 0 ;;
  -B)
    for a in "$@"; do
      case "$a" in
        *inventory_gen.py)
          [ -n "${STUB_GEN_MARKER:-}" ] && : > "$STUB_GEN_MARKER"
          exit "${STUB_GEN_RC:-0}" ;;
      esac
    done
    exit "${STUB_PREFLIGHT_RC:-0}" ;;
esac
exit 0
"""

# 真解释器 + 生成器替身: 门禁用**真**工具跑(端到端), 生成器用替身
# (免得为了跑通生成器而伪造一份「能过校验」的假清单 ⇒ ⇒ 假阳性)。
PY_REAL_STUB = """#!/bin/sh
for a in "$@"; do
  case "$a" in
    *inventory_gen.py)
      [ -n "${STUB_GEN_MARKER:-}" ] && : > "$STUB_GEN_MARKER"
      exit "${STUB_GEN_RC:-0}" ;;
  esac
done
exec "%(real)s" "$@"
"""

BAD_INVENTORY = """\
[[host]]
id = "cloud-vps-01"
zone = "cloud"
role = "vps"
os = "linux"
reach = "tailnet"
status = "active"
"""

GOOD_INVENTORY = """\
[[host]]
id = "cloud-vps-01"
zone = "cloud"
role = "vps"
os = "linux"
reach = "alias"
ssh_alias = "cloud-vps-01"
status = "active"
"""

OLD_INVENTORY = """\
[[host]]
id = "旧版本"
"""

FAKE_COLLECTOR = """\
# 目标机上那一份采集器(替身): 只暴露观察者表, 供门禁静态读取。
VPS_OBSERVER_TARGETS = {
    "cloud-vps-01": ("203.0.113.10", 22, "AAAAC3NzaC1lZDI1NTE5AAAAIFakeFakeFakeFakeFakeFakeFakeFakeFake00"),
}
"""


class Harness(unittest.TestCase):
    """临时目录 + 替身 ssh/rsync/python3, 跑**真**同步脚本。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        self.bin = self.tmp / "bin"
        self.src = self.tmp / "src"
        self.dst = self.tmp / "dst"
        self.state = self.tmp / "state"
        for d in (self.bin, self.src / "inventory", self.dst / "tools", self.state):
            d.mkdir(parents=True, exist_ok=True)

        self.candidate = self.tmp / "candidate-hosts.toml"
        self.rsync_log = self.tmp / "rsync.log"
        self.ssh_log = self.tmp / "ssh.log"
        self.gen_marker = self.tmp / "gen.marker"
        self._write_stub("ssh", SSH_STUB)
        self._write_stub("rsync", RSYNC_STUB)
        self._write_stub("python3", PY_STUB)
        (self.dst / "tools" / "collect.py").write_text(FAKE_COLLECTOR, encoding="utf-8")
        # 门禁工具的**占位**: 真正跑哪个由 python3 替身决定(退出码)⇒ ⇒ 端到端那组用真工具替换。
        (self.dst / "tools" / "inventory_sync_preflight.py").write_text(
            "# 替身: 退出码由 STUB_PREFLIGHT_RC 决定。\n", encoding="utf-8")
        # 生成器的**占位**: 只要它在 ⇒ ⇒ 脚本认为「派生工件可以重生成」⇒ ⇒
        # 真的生成动作被 python3 替身接管(见 PY_STUB)。
        (self.dst / "tools" / "inventory_gen.py").write_text(
            "# 替身: 生成动作由 python3 替身接管(只记 marker)。\n", encoding="utf-8")

    def _write_stub(self, name: str, body: str):
        p = self.bin / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
        return p

    def _env(self, **extra):
        env = dict(os.environ)
        env.update({
            "PATH": f"{self.bin}:{env.get('PATH', '')}",
            "FLEET_SRC_HOST": "src-host-not-me",
            "FLEET_SRC_REPO": str(self.src),
            "FLEET_REPO": str(self.dst),
            "FLEET_OPS_STATE": str(self.state),
            "FLEET_PYTHON": str(self.bin / "python3"),
            "STUB_CANDIDATE": str(self.candidate),
            "STUB_RSYNC_LOG": str(self.rsync_log),
            "STUB_SSH_LOG": str(self.ssh_log),
            "STUB_GEN_MARKER": str(self.gen_marker),
        })
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def _run(self, **extra):
        # §0.53: 断 stdin + 兜底超时 ⇒ ⇒ 免得脚本读 stdin 时把整轮单测挂死
        # 另经 tests/_run_guard: 整套单测的多线程 fork 死锁会让这里偶发超时假红。
        return _run_guard.run(["/bin/sh", str(SCRIPT)], capture_output=True, text=True,
                              env=self._env(**extra), timeout=120)

    def _log(self) -> str:
        p = self.state / "inventory-sync" / "sync.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _ssh_calls(self) -> str:
        return self.ssh_log.read_text(encoding="utf-8") if self.ssh_log.exists() else ""

    def _rsync_calls(self) -> str:
        return self.rsync_log.read_text(encoding="utf-8") if self.rsync_log.exists() else ""

    def _dst_inventory(self) -> str:
        p = self.dst / "inventory" / "hosts.toml"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _synced(self) -> bool:
        """「同步真的发生了」= 清单落成了候选内容 **且** 派生工件被本机重生成过。"""
        if not self.candidate.exists():
            return False
        if self._dst_inventory() != self.candidate.read_text(encoding="utf-8"):
            return False
        return self.gen_marker.exists()

    def _git_init_dst(self):
        """把中枢侧做成一个 git 仓 ⇒ ⇒ `git rev-parse HEAD` 有值 ⇒ ⇒ 祖先链守卫会真的跑。"""
        subprocess.run(["git", "init", "-q", str(self.dst)], check=True, timeout=60)
        subprocess.run(["git", "-C", str(self.dst), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True, timeout=60)


class GateBlocksSync(Harness):
    """② 阻断 ⇒ 拒绝同步; ③ 不可判 ⇒ 也拒绝; ④ 工具缺失 ⇒ 拒绝。"""

    def test_blocking_preflight_refuses_sync(self):
        self.candidate.write_text(BAD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=1)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(self._synced(), "阻断时仍发生了同步 ⇒ ⇒ 门禁形同虚设")
        self.assertIn("[BLOCK]", self._log())
        self.assertIn("阻断", self._log())

    def test_undecidable_preflight_refuses_sync(self):
        """fail-closed: 不可判 ⇒ ⇒ 拒绝(「读不到 ≠ 没有」)。"""
        self.candidate.write_text(BAD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=2)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(self._synced(), "不可判时仍发生了同步")
        self.assertIn("[BLOCK]", self._log())
        self.assertIn("不可判", self._log())

    def test_missing_preflight_tool_refuses_sync(self):
        """④ 门禁工具不在本机 ⇒ ⇒ 拒绝 ⇒ ⇒ 宁可清单不更新, 也不推不合约的清单。"""
        (self.dst / "tools" / "inventory_sync_preflight.py").unlink()
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run()
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(self._synced(), "门禁工具缺失时仍发生了同步")
        self.assertIn("[BLOCK]", self._log())

    def test_unreachable_source_is_a_normal_skip_not_a_block(self):
        """源机整体不可达 ⇒ ⇒ **既有**行为: 静默跳过、退出 0 ⇒ ⇒ 不是门禁阻断。

        ⚠ 这条是**刻意区分**的: 「源机暂时不可达」是常态, 「清单不合约」是异常
        ⇒ ⇒ 两者不许混成同一个退出码, 否则正常抖动会天天报警。
        """
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_SSH_FAIL="all")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(self._synced())
        self.assertIn("[skip]", self._log())

    def test_candidate_unreachable_refuses_sync(self):
        """源机可达、但**取不到候选清单** ⇒ ⇒ 门禁不可判 ⇒ ⇒ 拒绝。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_SSH_FAIL="cat")
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(self._synced())
        self.assertIn("[BLOCK]", self._log())
        self.assertIn("不可判", self._log())


class GateAllowsSync(Harness):
    def test_passing_preflight_allows_sync(self):
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self._synced(), "放行时却没有同步 ⇒ ⇒ 门禁把正常同步也挡了")
        self.assertIn("[ok] preflight 放行", self._log())


class LatchSelfHeal(Harness):
    """§0.48: 闩锁自愈 —— 一次部署改到清单后, 同步不该**永久**死掉。

    ⚠ 原实现拿中枢当前 hash 与**上次同步记录的** hash 比 ⇒ ⇒ 两者一旦不同就永远跳过
    ⇒ ⇒ 而中枢的清单是**跟着 git pull 一起变**的 ⇒ ⇒ 任何一次含清单变更的部署都会
    **永久**闩死同步 ⇒ ⇒ 实测 2026-12-10 13:40 起连续 [skip], 而两侧 md5 其实相同。
    """

    def _write_center_copy(self, content: str):
        (self.dst / "inventory").mkdir(parents=True, exist_ok=True)
        (self.dst / "inventory" / "hosts.toml").write_text(content, encoding="utf-8")

    def _write_last_hash(self, content: str):
        import hashlib
        p = self.state / "inventory-sync" / ".last_synced_hash"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(hashlib.md5(content.encode()).hexdigest(), encoding="utf-8")

    def test_center_equal_to_source_unblocks(self):
        """中枢 == 源端当前 ⇒ ⇒ 只是上次没记上 ⇒ ⇒ 闩锁自愈, 同步继续。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        self._write_center_copy(GOOD_INVENTORY)
        self._write_last_hash("更旧的版本\n")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self._synced(), "闩锁没解开 ⇒ ⇒ 同步被永久挡住了")
        self.assertIn("闩锁自愈", self._log())

    def test_local_handedit_is_protected(self):
        """中枢那份是**本地手改**(仓里没这个版本)⇒ ⇒ 仍然保护, 不同步。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        self._write_center_copy('[[host]]\nid = "手改的"\n')
        self._write_last_hash("更旧的版本\n")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(self._synced(), "本地手改被覆盖了 ⇒ ⇒ 保护失效")
        self.assertIn("[skip]", self._log())

    def test_committed_stale_version_is_syncable(self):
        """中枢那份是**仓里提交过的旧版本**(不是手改)⇒ ⇒ 可以安全同步。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        self._write_center_copy('[[host]]\nid = "旧版本"\n')
        self._write_last_hash("更旧的版本\n")
        self._git_init_dst()
        subprocess.run(["git", "-C", str(self.dst), "add", "inventory/hosts.toml"], check=True,
                        timeout=60)
        subprocess.run(["git", "-C", str(self.dst), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-q", "-m", "old version"], check=True, timeout=60)
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self._synced(), "仓里提交过的旧版本被当成手改 ⇒ ⇒ 保护过严")
        self.assertIn("非本地手改", self._log())


class SourceMustBeGitNotWorkspace(Harness):
    """⑥⑦ 源必须是 origin/main; 不许回退。§0.70 事故的直接防线。"""

    def test_candidate_is_read_from_origin_main(self):
        """候选清单只能取 `git show origin/main:inventory/hosts.toml`。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        calls = self._ssh_calls()
        self.assertIn("show origin/main:inventory/hosts.toml", calls,
                      "候选清单不是从 origin/main 取的 ⇒ ⇒ 源仍是源机工作区 ⇒ ⇒ §0.70 会复发")
        self.assertNotIn("cat ", calls,
                         "脚本仍在用 `cat <repo>/inventory/hosts.toml` 读源机**工作区** ⇒ ⇒ §0.70 会复发")

    def test_workspace_shape_is_not_used(self):
        """⚠ ssh 替身对**工作区形状**刻意失败 ⇒ ⇒ 脚本若读工作区必然拿不到候选。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self._synced(), "脚本没能从 origin/main 拿到候选 ⇒ ⇒ 说明它读的是工作区")

    def test_ancestor_chain_failure_refuses_sync(self):
        """⑦ 中枢 HEAD 不在源机 origin/main 的祖先链上 ⇒ ⇒ 拒绝同步(不许回退)。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        self._git_init_dst()
        out = self._run(STUB_PREFLIGHT_RC=0, STUB_ANCESTOR_RC=1)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertFalse(self._synced(), "祖先链判定失败仍同步了 ⇒ ⇒ 清单会被往回拖")
        self.assertIn("[BLOCK]", self._log())
        self.assertIn("祖先链", self._log())

    def test_ancestor_chain_ok_allows_sync(self):
        """祖先链判定通过 ⇒ ⇒ 正常同步(不许把守卫写成「永远拒绝」)。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        self._git_init_dst()
        out = self._run(STUB_PREFLIGHT_RC=0, STUB_ANCESTOR_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self._synced())
        self.assertIn("祖先链", self._log())


class DerivedArtifactsAreRegeneratedLocally(Harness):
    """⑧⑨ 派生工件由本机重生成; 生成器不可用 ⇒ 写入前拒绝; 生成失败 ⇒ 回滚。"""

    def test_no_rsync_of_source_workspace(self):
        """generated/ 与清单都**不许** rsync 源机工作区(那份同样落后)。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self._rsync_calls().strip(), "",
                         "同步脚本仍在 rsync 源机工作区 ⇒ ⇒ 旧产物会被拖回中枢")

    def test_generator_is_called(self):
        """本机生成器必须真的被调用(否则派生工件与清单不同源)。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(self.gen_marker.exists(), "生成器没被调用 ⇒ ⇒ generated/ 与清单不同源")

    def test_missing_generator_refuses_before_writing(self):
        """生成器不在本机 ⇒ ⇒ **在写清单之前**就拒绝 ⇒ ⇒ 不留「清单新、工件旧」。"""
        (self.dst / "tools" / "inventory_gen.py").unlink()
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertNotEqual(self._dst_inventory(), GOOD_INVENTORY,
                            "生成器不可用却把清单写了 ⇒ ⇒ 派生工件会停在旧版本")
        self.assertIn("[BLOCK]", self._log())

    def test_generator_failure_rolls_back_inventory(self):
        """生成失败 ⇒ ⇒ 回滚清单 ⇒ ⇒ 清单与派生工件保持同源。"""
        self.candidate.write_text(GOOD_INVENTORY, encoding="utf-8")
        (self.dst / "inventory").mkdir(parents=True, exist_ok=True)
        (self.dst / "inventory" / "hosts.toml").write_text(OLD_INVENTORY, encoding="utf-8")
        out = self._run(STUB_PREFLIGHT_RC=0, STUB_GEN_RC=1)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(self._dst_inventory(), OLD_INVENTORY,
                         "生成失败却把新清单留在中枢 ⇒ ⇒ 清单与工件错位")
        self.assertIn("[FAIL]", self._log())
        self.assertIn("回滚", self._log())


class GateIsWiredCorrectly(unittest.TestCase):
    """① 门禁在写入之前; ⑤ 判的是目标机那份采集器。"""

    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")
        self.lines = self.text.splitlines()

    def test_gate_precedes_write(self):
        gate = next(i for i, l in enumerate(self.lines) if "inventory_sync_preflight.py" in l)
        write = next(i for i, l in enumerate(self.lines) if l.strip().startswith("cp -f "))
        self.assertLess(gate, write,
                        "门禁必须跑在写清单之前 ⇒ ⇒ 不合约的清单才永远不落盘")

    def test_script_never_calls_rsync(self):
        for l in self.lines:
            self.assertFalse(l.strip().startswith("rsync"),
                             f"同步脚本仍在调用 rsync ⇒ ⇒ 会把源机工作区的旧产物拖回中枢: {l}")

    def test_source_is_origin_main(self):
        self.assertIn("show origin/main:inventory/hosts.toml", self.text)
        self.assertNotIn("cat '$SRC_REPO/inventory/hosts.toml'", self.text,
                         "源必须是 git 里那一份 ⇒ ⇒ 不许读源机工作区")

    def test_collector_is_the_target_machine_one(self):
        self.assertIn('COLLECTOR="$DST_REPO/tools/collect.py"', self.text)
        self.assertNotIn('COLLECTOR="$SRC_REPO/tools/collect.py"', self.text,
                         "必须判**目标机**现有的采集器 ⇒ ⇒ 源机那份不算数")

    def test_inventory_argument_is_the_candidate(self):
        self.assertIn('--inventory "$CANDIDATE"', self.text)
        self.assertIn('--collector "$COLLECTOR"', self.text)

    def test_shell_hygiene(self):
        self.assertEqual(subprocess.run(["/bin/sh", "-n", str(SCRIPT)],
                                        capture_output=True).returncode, 0)
        self.assertNotIn("\t", self.text)


class EndToEndWithRealPreflight(Harness):
    """⑩ 拿**真**门禁工具跑**真**脚本: §0.36 那个形状的清单必须被拒。"""

    def setUp(self):
        super().setUp()
        if sys.version_info < (3, 11):
            self.skipTest(f"真门禁工具需要 tomllib(Python ≥3.11), 当前 {sys.version_info}")
        shutil.copyfile(PREFLIGHT, self.dst / "tools" / "inventory_sync_preflight.py")
        # 真解释器跑门禁; 生成器仍用替身(见 PY_REAL_STUB 的说明)。
        wrapper = self.bin / "py-real"
        wrapper.write_text(PY_REAL_STUB % {"real": sys.executable}, encoding="utf-8")
        wrapper.chmod(0o755)

    def _run_real(self, inventory: str):
        self.candidate.write_text(inventory, encoding="utf-8")
        env = self._env()
        env["FLEET_PYTHON"] = str(self.bin / "py-real")
        # §0.53: 断 stdin + 兜底超时 ⇒ ⇒ 免得脚本读 stdin 时把整轮单测挂死
        return _run_guard.run(["/bin/sh", str(SCRIPT)], capture_output=True, text=True, env=env,
                              timeout=120)

    def test_section036_shape_is_rejected(self):
        out = self._run_real(BAD_INVENTORY)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertFalse(self._synced(), "§0.36 那个形状的清单被同步了 ⇒ ⇒ 事故可复现")
        self.assertIn("[BLOCK]", self._log())
        self.assertIn("vps-contract", self._log())

    def test_compliant_inventory_is_allowed(self):
        out = self._run_real(GOOD_INVENTORY)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertTrue(self._synced())
        self.assertIn("[ok] preflight 放行", self._log())


if __name__ == "__main__":
    unittest.main()
