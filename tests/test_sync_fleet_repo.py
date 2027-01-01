"""节点侧仓同步器 `tools/sync-fleet-repo.sh` 的**契约**(2026-12-11, 台账 §0.81)。

背景(实测, 不是推断):
  control-01(mini-home-01)的仓副本停在 `41fedbe`(2026-12-03)⇒ ⇒ 比 origin/main **落后 343 个提交**
  ⇒ ⇒ 它生成的 `generated/ssh_config.fleet` 里 studio-01 还指着改址前的旧 IP
  ⇒ ⇒ 「Studio 配置归档备份」连续 6 天空窗(备份 rsync 到一个不再存在的地址 ⇒ 超时 ⇒
  没有产物 ⇒ 没有告警)⇒ ⇒ 而根因是**这台机器根本没有仓同步机制**。

本文件逐条钉住「同步**不覆盖在途改动**」这件事:
  ① **源必须是 origin/main** ⇒ ⇒ 绝不读任何人的工作区(§0.70 的实测事故形状)。
  ② **防回退**: 本机 HEAD 必须在 origin/main 的祖先链上 ⇒ ⇒ 否则拒绝(宁可不同步)。
  ③ **规则1 可丢**: 本地脏内容 == origin/main 同路径 blob ⇒ ⇒ 已在上游 ⇒ ⇒ 可丢。
  ④ **规则2 可丢**: 本地脏内容 == 上游**某个祖先提交**的同路径 blob ⇒ ⇒ 只是旧版本复活 ⇒ ⇒ 可丢。
  ⑤ **规则3 可丢**: 脏路径在 `generated/` 下 ⇒ ⇒ 派生产物 ⇒ ⇒ 可丢(会由本机生成器重生成)。
  ⑥ **真·在途 ⇒ 阻断**: 内容不在上游任何版本里 ⇒ ⇒ 退出码 2 ⇒ ⇒ **文件逐字节留在原地**。
  ⑦ **未跟踪新文件 ⇒ 阻断**: 上游没有同路径 ⇒ ⇒ 不删不动。
  ⑧ **未跟踪但内容已在上游 ⇒ 可丢**: 移进备份(不是删)⇒ ⇒ 合并才让位。
  ⑨ **写前备份**: 动任何东西之前先落 tar(带 sha256)+ patch + git 分支。
  ⑩ **写前探依赖**: 生成器/解释器不可用 ⇒ ⇒ 写入前就拒绝(不留错位)。
  ⑪ **合并只快进**: 只 ff-only ⇒ ⇒ 不在本机造提交。
  ⑫ **合并后自检**: 派生工件不一致 ⇒ ⇒ 回滚到合并前 ⇒ ⇒ 绝不留「清单新、工件旧」。
  ⑬ **远端不可达 = 阈值内瞬时跳过**(退出码 0)⇒ ⇒ 超阈值(默认 24h)持续不可达升级为阻断(退出码 4)⇒
    **没配远端 = 阻断**(退出码 4)；所有非 dry-run 结果均落 `state.json` 供巡检读时间戳。
  ⑭ **幂等**: 同步后再跑一次 ⇒ ⇒ 无变更、退出码 0。

用例 hermetic: 全部在临时目录里造 git 世界(裸仓当远端 + 克隆当节点仓)⇒ ⇒
不连任何真机、不读任何真机状态、不碰真实仓。真机行为只在合入后由 launchd 作业驱动。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "sync-fleet-repo.sh"

# git 身份: 临时仓里不许依赖机器的全局配置 ⇒ ⇒ 每条命令都显式带上。
GIT_ENV = {
    "GIT_AUTHOR_NAME": "fleet-ops-test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "fleet-ops-test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_TERMINAL_PROMPT": "0",
}

# 派生产物生成器替身: 只需要支持 --check / --write 两个开关。
GEN_STUB = """#!/usr/bin/env python3
import sys
sys.exit(0)
"""


def git(*args, cwd=None, check=True):
    env = dict(os.environ)
    env.update(GIT_ENV)
    # ⚠ timeout 与 stdin=DEVNULL 是硬契约(§0.53): 没有 timeout 的子进程
    #   一旦卡住 ⇒ ⇒ 整轮单测永久挂死 ⇒ ⇒ CI 上看不出来(那边 stdin 本来就是 /dev/null)。
    result = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None,
                            capture_output=True, text=True, env=env,
                            timeout=60, stdin=subprocess.DEVNULL)
    if check and result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} 失败 rc={result.returncode}: {result.stderr}")
    return result


class SyncFleetRepoTest(unittest.TestCase):
    """每个用例一套临时 git 世界: 裸仓(远端) + 克隆(节点仓) + 种子仓(上游作者)。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fleet-repo-sync-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.origin = self.tmp / "origin.git"
        self.seed = self.tmp / "seed"
        self.work = self.tmp / "work"
        self.state = self.tmp / "state"

        git("init", "--quiet", "--bare", "-b", "main", str(self.origin))
        self.seed.mkdir()
        git("init", "--quiet", "-b", "main", str(self.seed))
        self._write(self.seed / "inventory" / "hosts.toml", "# hosts\n")
        self._write(self.seed / "generated" / "INVENTORY.md", "# inv\n")
        self._write(self.seed / "tools" / "inventory_gen.py", GEN_STUB)
        self._write(self.seed / "notes.txt", "v1\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "seed", cwd=self.seed)
        git("remote", "add", "origin", str(self.origin), cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)

        git("clone", "--quiet", str(self.origin), str(self.work))
        git("config", "user.name", "fleet-ops-test", cwd=self.work)
        git("config", "user.email", "test@example.invalid", cwd=self.work)
        self.state.mkdir()

    @staticmethod
    def _write(path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def upstream_commit(self, text="v2\n", path="notes.txt"):
        """在上游(种子仓)落一个新提交并推送 ⇒ ⇒ 节点仓落后了。"""
        self._write(self.seed / path, text)
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "upstream change", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)

    def run_sync(self, *extra, env=None):
        base = dict(os.environ)
        base.update(GIT_ENV)
        base["FLEET_OPS_STATE"] = str(self.state)
        base["FLEET_PYTHON"] = sys.executable
        base.update(env or {})
        # ⚠ 同上: timeout 必给(同步器会跑 git fetch/merge ⇒⇒ 可能慢)⇒ ⇒ 不许挂死整轮。
        return subprocess.run([str(SCRIPT), "--repo", str(self.work), *extra],
                              capture_output=True, text=True, env=base,
                              timeout=300, stdin=subprocess.DEVNULL)

    def head(self, repo=None):
        return git("rev-parse", "HEAD", cwd=repo or self.work).stdout.strip()

    def sha(self, path: Path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    # ── ① 源必须是 origin/main ────────────────────────────────────────────
    def test_clean_tree_fast_forwards_to_origin_main(self):
        self.upstream_commit()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head(), git("rev-parse", "main", cwd=self.seed).stdout.strip())

    def test_source_is_origin_main_not_the_working_copy(self):
        """节点仓工作区里的文件**不是源** ⇒ ⇒ 远端没有的提交不会被同步进来。"""
        self._write(self.work / "local_only.txt", "not upstream\n")
        git("add", "-A", cwd=self.work)
        git("commit", "--quiet", "-m", "local commit", cwd=self.work)
        self.upstream_commit()
        result = self.run_sync()
        # 本机有不在上游历史里的提交 ⇒ ⇒ 防回退闸拦住 ⇒ ⇒ 退出码 3
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("祖先链", result.stdout)

    # ── ② 防回退 ─────────────────────────────────────────────────────────
    def test_rollback_guard_refuses_when_local_head_not_in_ancestor_chain(self):
        self._write(self.work / "local_only.txt", "x\n")
        git("add", "-A", cwd=self.work)
        git("commit", "--quiet", "-m", "diverged", cwd=self.work)
        before = self.head()
        self.upstream_commit()
        result = self.run_sync()
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.head(), before, "被拒绝时本机 HEAD 不得变动")

    # ── ③ 规则1: 内容已在上游 ⇒ 可丢 ─────────────────────────────────────
    def test_rule1_local_content_already_upstream_is_dropped(self):
        self.upstream_commit(text="v2\n")
        # 节点仓把 notes.txt 改成与上游**完全相同**的内容(但本地 HEAD 还是 v1)
        self._write(self.work / "notes.txt", "v2\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head(), git("rev-parse", "main", cwd=self.seed).stdout.strip())
        self.assertEqual((self.work / "notes.txt").read_text(), "v2\n")

    # ── ④ 规则2: 旧版本复活 ⇒ 可丢 ───────────────────────────────────────
    def test_rule2_stale_upstream_version_is_dropped(self):
        old = (self.work / "notes.txt").read_text()
        self.upstream_commit(text="v2\n")
        # 节点仓把文件改成上游**上一个版本**的内容(旧版本复活)
        self._write(self.work / "notes.txt", old)
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head(), git("rev-parse", "main", cwd=self.seed).stdout.strip())
        self.assertEqual((self.work / "notes.txt").read_text(), "v2\n")

    # ── ⑤ 规则3: 派生产物 ⇒ 可丢 ─────────────────────────────────────────
    def test_rule3_generated_artifact_is_dropped(self):
        self.upstream_commit(text="v2\n")
        self._write(self.work / "generated" / "INVENTORY.md", "# 手工改坏的派生产物\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head(), git("rev-parse", "main", cwd=self.seed).stdout.strip())
        self.assertNotIn("手工改坏", (self.work / "generated" / "INVENTORY.md").read_text())

    # ── ⑥ 真·在途 ⇒ 阻断且逐字节保留(核心契约)───────────────────────────
    def test_in_flight_change_blocks_and_is_byte_identical_after(self):
        self.upstream_commit(text="v2\n")
        payload = "# 这是真正的在途改动, 上游任何版本里都没有\n"
        self._write(self.work / "notes.txt", payload)
        before = self.sha(self.work / "notes.txt")
        head_before = self.head()
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("[BLOCK]", result.stdout)
        self.assertIn("notes.txt", result.stdout)
        self.assertEqual(self.sha(self.work / "notes.txt"), before, "在途改动必须逐字节保留")
        self.assertEqual(self.head(), head_before, "被阻断时不得发生任何合并")

    def test_blocked_run_does_not_touch_other_files_either(self):
        """阻断是**整体**的 ⇒ ⇒ 连「机器判定可丢」的文件也不能在阻断时被丢掉。"""
        self.upstream_commit(text="v2\n")
        self._write(self.work / "notes.txt", "# 在途\n")
        self._write(self.work / "generated" / "INVENTORY.md", "# 派生产物脏\n")
        gen_before = self.sha(self.work / "generated" / "INVENTORY.md")
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.sha(self.work / "generated" / "INVENTORY.md"), gen_before)

    # ── ⑦ 未跟踪新文件 ⇒ 阻断 ────────────────────────────────────────────
    def test_untracked_new_file_blocks_and_is_not_deleted(self):
        self.upstream_commit()
        self._write(self.work / "brand_new.py", "# 我自己的新东西\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertTrue((self.work / "brand_new.py").exists(), "未跟踪文件不得被删")

    # ── ⑧ 未跟踪但内容已在上游 ⇒ 移进备份(不是删)────────────────────────
    def test_untracked_matching_upstream_is_moved_into_backup(self):
        self.upstream_commit(text="v2\n")
        # 先让上游有这个路径, 再在节点仓放一个**未跟踪**的同内容副本
        self._write(self.seed / "newfile.py", "same\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "add newfile", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        self._write(self.work / "newfile.py", "same\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.work / "newfile.py").exists(), "上游的同内容文件应当被合并带下来")
        self.assertFalse(git("ls-files", "--error-unmatch", "newfile.py",
                             cwd=self.work, check=False).returncode != 0)

    def test_untracked_stale_upstream_version_is_moved_into_backup(self):
        """未跟踪 + 内容 == 上游某个祖先版本 ⇒ ⇒ 也是「旧版本复活」⇒ ⇒ 可丢。

        (实测形状: control-01 的 tools/service_inventory.py —— 本地是未跟踪文件,
         内容等于上游 41fedbe 时代那一版 ⇒ ⇒ 若不认这条, 同步会永远卡住。)
        """
        # 上游先加 old.txt(v1) —— 此时节点仓的 HEAD 还**没有**这个文件
        self._write(self.seed / "old.txt", "v1\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "add old.txt v1", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        # 节点仓里放一个**未跟踪**的 old.txt, 内容 == 上游 v1 那版
        #   (这就是 control-01 的真实形状: 本机 HEAD 早于该文件进仓, 本地却有一份旧版)
        self._write(self.work / "old.txt", "v1\n")
        self.assertIn("?? old.txt", git("status", "--porcelain", cwd=self.work).stdout)
        # 上游把 old.txt 改成 v2 ⇒ ⇒ 节点仓落后 2 个提交
        self._write(self.seed / "old.txt", "v2\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "bump old.txt", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.work / "old.txt").read_text(), "v2\n",
                         "旧版本应被丢弃, 上游版本应被带下来")

    def test_untracked_dir_matching_upstream_expanded_and_synced(self):
        """未跟踪目录里文件与上游完全一致时，-uall 展开后按文件判 DROP_UNTRACKED，不误判整目录 KEEP。"""
        self._write(self.seed / "u_pkg" / "a.py", "same-a\n")
        self._write(self.seed / "u_pkg" / "sub" / "b.py", "same-b\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "add u_pkg files", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        # 节点仓 HEAD 还没有 u_pkg，工作区手工放着同名同内容未跟踪目录
        self._write(self.work / "u_pkg" / "a.py", "same-a\n")
        self._write(self.work / "u_pkg" / "sub" / "b.py", "same-b\n")
        self.assertIn("?? u_pkg/", git("status", "--porcelain", cwd=self.work).stdout,
                      "前置：默认 porcelain 确实把目录折叠成 ?? u_pkg/")
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.work / "u_pkg" / "a.py").read_text(), "same-a\n")
        self.assertEqual((self.work / "u_pkg" / "sub" / "b.py").read_text(), "same-b\n")
        self.assertEqual(git("status", "--porcelain", cwd=self.work).stdout.strip(), "")
        # 备份 files.tar.gz 中也包含了目录内未跟踪文件（原 ?? dir/ 下 cp -p 目录失败会漏掉）
        import tarfile
        baks = sorted((self.state / "repo-sync" / "backups").glob("wip-*"), key=lambda p: p.stat().st_mtime)
        self.assertTrue(baks)
        with tarfile.open(baks[-1] / "files.tar.gz") as tf:
            names = tf.getnames()
        self.assertTrue(any(n.endswith("u_pkg/a.py") for n in names), f"备份漏了 u_pkg/a.py: {names}")

    def test_untracked_dir_partial_local_only_blocks_with_exact_file_path(self):
        """目录内混入本地独有文件时，KEEP paths 精确到该文件，不污染其它纯上游同内容文件路径。"""
        self._write(self.seed / "mixed_pkg" / "tracked_like.py", "up\n")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "add mixed_pkg file", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        self._write(self.work / "mixed_pkg" / "tracked_like.py", "up\n")
        self._write(self.work / "mixed_pkg" / "local_only.py", "mine\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        st = json.loads((self.state / "repo-sync" / "state.json").read_text())
        self.assertEqual(st.get("status"), "blocked")
        self.assertEqual(st.get("paths"), ["mixed_pkg/local_only.py"])
        self.assertTrue((self.work / "mixed_pkg" / "local_only.py").exists())
        self.assertEqual((self.work / "mixed_pkg" / "tracked_like.py").read_text(), "up\n")

    # ── ⑨ 写前备份 ───────────────────────────────────────────────────────
    def test_backup_is_written_before_any_change(self):
        self.upstream_commit(text="v2\n")
        self._write(self.work / "notes.txt", "# 在途\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        backups = list((self.state / "repo-sync" / "backups").glob("wip-*"))
        self.assertTrue(backups, "必须留下写前备份目录")
        bak = backups[0]
        self.assertTrue((bak / "files.tar.gz").exists())
        self.assertTrue((bak / "files.sha256").exists())
        self.assertTrue((bak / "worktree.patch").exists())
        # 备份里的内容与当时的在途文件一致
        import tarfile
        with tarfile.open(bak / "files.tar.gz") as tf:
            member = tf.extractfile("./notes.txt")
            self.assertIsNotNone(member)
            self.assertIn("在途", member.read().decode())

    # ── ⑩ 写前探依赖 ─────────────────────────────────────────────────────
    def test_missing_generator_refuses_before_writing(self):
        """生成器**在这个仓里从来没有过**(不是被删掉)⇒ ⇒ 树是干净的 ⇒ ⇒
        依赖闸才是唯一的拦截点 ⇒ ⇒ 必须拒绝, 且不得发生任何合并。"""
        # 上游把生成器彻底删掉并推送
        git("rm", "--quiet", "tools/inventory_gen.py", cwd=self.seed)
        git("commit", "--quiet", "-m", "remove generator", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        # 节点仓对齐到「没有生成器」的上游 ⇒ ⇒ 树干净
        git("fetch", "--quiet", "origin", cwd=self.work)
        git("reset", "--hard", "origin/main", cwd=self.work)
        # 再让上游前进一步 ⇒ ⇒ 节点仓落后 ⇒ ⇒ 同步器会走到依赖闸
        self.upstream_commit(text="v3\n")
        head_before = self.head()
        result = self.run_sync()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn("生成器", result.stdout)
        self.assertEqual(self.head(), head_before)

    def test_python_without_tomllib_refuses(self):
        self.upstream_commit()
        fake = self.tmp / "no_tomllib_python"
        fake.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        fake.chmod(0o755)
        head_before = self.head()
        result = self.run_sync(env={"FLEET_PYTHON": str(fake)})
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertEqual(self.head(), head_before)

    def test_explicit_python_is_exclusive(self):
        """指定了解释器就**只用它** ⇒ ⇒ 不用偷偷换别的(否则「验 A 却验了 B」)。"""
        self.upstream_commit()
        fake = self.tmp / "fake_python"
        # 这个假解释器**有** tomllib(用一个真 python 包一层), 但 --check 应当走它
        fake.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
        fake.chmod(0o755)
        result = self.run_sync(env={"FLEET_PYTHON": str(fake)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # ── ⑪ 只快进 ─────────────────────────────────────────────────────────
    def test_merge_is_fast_forward_only(self):
        self.upstream_commit()
        before = self.head()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(git("rev-list", "--count", f"{before}..HEAD",
                              cwd=self.work).stdout.strip(), "1")
        self.assertEqual(git("rev-list", "--count", "HEAD..origin/main",
                              cwd=self.work).stdout.strip(), "0")

    # ── ⑫ 合并后自检 ─────────────────────────────────────────────────────
    def test_generated_inconsistency_rolls_back(self):
        """上游带进来的派生工件与清单不一致 ⇒ ⇒ 回滚 ⇒ ⇒ 绝不留错位。"""
        self.upstream_commit(text="v2\n")
        # 让上游的 generated/ 与 inventory/ 不自洽(生成器替身判不一致)
        (self.work / "tools" / "inventory_gen.py").write_text(
            "#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n", encoding="utf-8")
        git("add", "-A", cwd=self.work)
        git("commit", "--quiet", "-m", "bad generator", cwd=self.work)
        # 但本机 HEAD 必须仍在祖先链上 ⇒ ⇒ 换一个方式: 让**上游**提交坏生成器
        git("reset", "--hard", "HEAD~1", cwd=self.work)
        (self.seed / "tools" / "inventory_gen.py").write_text(
            "#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n", encoding="utf-8")
        git("add", "-A", cwd=self.seed)
        git("commit", "--quiet", "-m", "bad upstream generator", cwd=self.seed)
        git("push", "--quiet", "origin", "main", cwd=self.seed)
        head_before = self.head()
        result = self.run_sync()
        self.assertIn(result.returncode, (5, 6), result.stdout + result.stderr)
        self.assertEqual(self.head(), head_before, "自检不过必须回滚到合并前")

    # ── ⑬ 远端不可达 vs 没配远端 ─────────────────────────────────────────
    def test_unreachable_remote_is_a_skip_not_a_failure(self):
        git("remote", "set-url", "origin", str(self.tmp / "nope.git"), cwd=self.work)
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[skip]", result.stdout)

    def test_transient_unreachable_writes_valid_skipped_state_json(self):
        git("remote", "set-url", "origin", str(self.tmp / "nope.git"), cwd=self.work)
        result = self.run_sync("--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        stdout_last = [l for l in result.stdout.splitlines() if l.strip()][-1]
        receipt = json.loads(stdout_last)
        self.assertEqual(receipt["status"], "skipped")
        self.assertEqual(receipt["reason"], "remote unreachable")
        self.assertIn("unreachable_age_s", receipt)
        state_path = self.state / "repo-sync" / "state.json"
        self.assertTrue(state_path.exists(), "skip 分支也必须写 state.json，否则巡检看不到失联时长")
        st = json.loads(state_path.read_text())
        self.assertEqual(st["status"], "skipped")
        self.assertIn("last_fetch_ok", st)

    def test_persistent_unreachable_beyond_threshold_blocks_with_exit_4(self):
        first = self.run_sync()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        lfo = self.state / "repo-sync" / "last-fetch-ok.epoch"
        self.assertTrue(lfo.exists(), "成功 fetch 后必须落 last-fetch-ok 标记")
        lfo.write_text(str(int(time.time()) - 4000) + "\n")
        head_before = self.head()
        git("remote", "set-url", "origin", str(self.tmp / "nope.git"), cwd=self.work)
        result = self.run_sync("--json", env={"FLEET_REPO_SYNC_STALE_SEC": "3600"})
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        out_receipt = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(out_receipt["status"], "blocked")
        self.assertEqual(out_receipt["rc"], 4)
        self.assertEqual(self.head(), head_before, "超阈值阻断不得改动本地 HEAD")
        st = json.loads((self.state / "repo-sync" / "state.json").read_text())
        self.assertEqual(st["status"], "blocked")
        self.assertIn("持续不可达", st["reason"])

    def test_persistent_unreachable_below_custom_threshold_still_skips(self):
        first = self.run_sync()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        lfo = self.state / "repo-sync" / "last-fetch-ok.epoch"
        lfo.write_text(str(int(time.time()) - 100) + "\n")
        git("remote", "set-url", "origin", str(self.tmp / "nope.git"), cwd=self.work)
        result = self.run_sync(env={"FLEET_REPO_SYNC_STALE_SEC": "3600"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[skip]", result.stdout)

    def test_in_sync_path_writes_state_json(self):
        self.upstream_commit()
        first = self.run_sync()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = self.run_sync()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        st = json.loads((self.state / "repo-sync" / "state.json").read_text())
        self.assertEqual(st["status"], "in-sync")
        self.assertEqual(st["behind"], 0)
        self.assertGreater(st["last_fetch_ok"], 0)

    def test_g3_in_flight_block_writes_blocked_state_with_paths(self):
        self.upstream_commit(text="v2\n")
        self._write(self.work / "notes.txt", "# 本地独有在途改动\n")
        result = self.run_sync()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        state_path = self.state / "repo-sync" / "state.json"
        self.assertTrue(state_path.exists(), "G3 在途阻断必须写 state.json")
        st = json.loads(state_path.read_text())
        self.assertEqual(st["status"], "blocked")
        self.assertEqual(st["reason"], "in-flight local changes protected")
        self.assertIn("notes.txt", st.get("paths", []))
        self.assertEqual(st["head"], self.head())

    def test_missing_remote_configuration_blocks(self):
        git("remote", "remove", "origin", cwd=self.work)
        result = self.run_sync()
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)

    # ── ⑭ 幂等 ───────────────────────────────────────────────────────────
    def test_second_run_is_a_noop(self):
        self.upstream_commit()
        first = self.run_sync()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        head_after_first = self.head()
        second = self.run_sync()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.head(), head_after_first)
        self.assertIn("无需同步", second.stdout)

    def test_concurrent_live_lock_skips_without_touching_head_or_removing_lock(self):
        self.upstream_commit()
        lock_dir = self.state / "repo-sync" / "sync.lock.d"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(str(os.getpid()), encoding="utf-8")  # 测试进程自身存活
        head_before = self.head()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("锁", result.stdout)
        self.assertEqual(self.head(), head_before, "持锁冲突时不得快进")
        self.assertTrue((lock_dir / "pid").exists(), "非持锁者绝不能删别人的锁")
        self.assertFalse((self.state / "repo-sync" / "state.json").exists())

    def test_dead_pid_lock_is_replaced_and_released_after_sync(self):
        dead_pid = int(subprocess.run(["/bin/sh", "-c", "echo $$"], capture_output=True, text=True,
                                      timeout=10, stdin=subprocess.DEVNULL).stdout.strip())
        lock_dir = self.state / "repo-sync" / "sync.lock.d"
        lock_dir.mkdir(parents=True)
        (lock_dir / "pid").write_text(str(dead_pid), encoding="utf-8")
        self.upstream_commit()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(lock_dir.exists(), "同步完成后 EXIT trap 必须释放锁目录")

    def test_fetch_timeout_kills_whole_ssh_process_group(self):
        # 伪造一个卡死的 ssh：派生孙进程 2s 后落标记文件，自身 sleep 30s。
        # 若超时只杀直接子进程，孙进程 2s 后仍会写出 MARKER；整组 killpg 则 MARKER 永不出现。
        marker = self.tmp / "grandchild_survived.marker"
        fake_ssh = self.tmp / "fake-ssh-hang.sh"
        fake_ssh.write_text(
            "#!/bin/sh\n( sleep 2; echo survived > '" + str(marker) + "' ) &\nsleep 30\n",
            encoding="utf-8",
        )
        fake_ssh.chmod(0o755)
        git("remote", "set-url", "origin", "ssh://git@unreachable.invalid/repo.git", cwd=self.work)
        t0 = time.time()
        result = self.run_sync(env={
            "GIT_SSH_COMMAND": str(fake_ssh),
            "FLEET_REPO_SYNC_FETCH_TIMEOUT": "1",
        })
        elapsed = time.time() - t0
        self.assertLess(elapsed, 25, f"fetch 超时未及时返回: {elapsed:.1f}s")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[skip]", result.stdout)
        st = json.loads((self.state / "repo-sync" / "state.json").read_text())
        self.assertEqual(st.get("status"), "skipped")
        self.assertFalse((self.state / "repo-sync" / "sync.lock.d").exists(), "超时跳过后锁也应释放")
        time.sleep(2.8)
        self.assertFalse(marker.exists(), "孙进程在 fetch 超时后存活并执行了后续写操作(killpg 未生效)")

    def test_fetch_retry_attempts_count_is_honored(self):
        cnt_file = self.tmp / "ssh-attempts.count"
        fake_ssh = self.tmp / "fake-ssh-count.sh"
        fake_ssh.write_text(
            "#!/bin/sh\necho x >> '" + str(cnt_file) + "'\nsleep 30\n",
            encoding="utf-8",
        )
        fake_ssh.chmod(0o755)
        git("remote", "set-url", "origin", "ssh://git@unreachable.invalid/repo.git", cwd=self.work)
        result = self.run_sync(env={
            "GIT_SSH_COMMAND": str(fake_ssh),
            "FLEET_REPO_SYNC_FETCH_TIMEOUT": "1",
            "FLEET_REPO_SYNC_FETCH_ATTEMPTS": "3",
        })
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = cnt_file.read_text().splitlines() if cnt_file.exists() else []
        self.assertEqual(len(lines), 3, f"期望恰好 3 次 fetch 尝试，实际 {len(lines)}")
        self.assertFalse((self.state / "repo-sync" / "sync.lock.d").exists())

    def test_dry_run_changes_nothing(self):
        self.upstream_commit()
        head_before = self.head()
        result = self.run_sync("--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.head(), head_before)
        self.assertIn("[dry-run]", result.stdout)

    # ── 形状契约: 不许做危险动作 ──────────────────────────────────────────
    def test_script_never_pushes_or_cleans(self):
        body = SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("git push", "git clean", "rm -rf", "git reset --hard origin"):
            self.assertNotIn(forbidden, body, f"脚本不许出现 {forbidden}")

    def test_script_never_force_checkouts_from_upstream(self):
        """不许 `git checkout <ref> -- <path>` 绕过分类器直接取上游内容。"""
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("checkout $REMOTE", body)
        self.assertNotIn('checkout "$REMOTE"', body)

    def test_shell_hygiene(self):
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("\t", body, "脚本里不许有 tab")
        self.assertTrue(body.startswith("#!/bin/sh"))

    def test_state_file_is_written_on_success(self):
        self.upstream_commit()
        result = self.run_sync()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.state / "repo-sync" / "state.json"
        self.assertTrue(state.exists(), "必须写状态文件, 否则巡检看不到漂移")
        self.assertIn('"status":"synced"', state.read_text())


if __name__ == "__main__":
    unittest.main()
