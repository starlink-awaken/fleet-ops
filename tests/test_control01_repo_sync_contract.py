"""control-01 仓同步机制的**四件套一致性**(2026-12-11, 台账 §0.81)。

这个机制由四个文件组成, 每一个都能单独被改坏 ⇒ ⇒ 所以必须有一个**机器可判**的
一致性守卫, 否则四份会各自漂移:

  ① `tools/sync-fleet-repo.sh`               —— 执行体(节点侧仓同步器)
  ② `hosts/control-01/launchd/com.fleetops.sync-fleet-repo.plist` —— 作业模板(用户域)
  ③ `config/schedule.toml` 的 `[[job]]`        —— **调度行的唯一真源**(谁负责这个作业)
  ④ `scripts/sync_control01.sh`               —— 收敛脚本(从源机下发 + 装作业)

契约:
  ① plist 的 Label 必须等于 `com.fleetops.<schedule.toml 里的 job.name>`。
  ② plist 的 StartInterval 必须等于 schedule.toml 里 `kind = "interval:N"` 的 N。
  ③ plist 的 ProgramArguments 里必须有**脚本文件本体**(不是它的包装器)⇒ ⇒
     且它的 basename 必须等于 schedule.toml 的 `cmd` 里的脚本名
     ⇒ ⇒ 否则 `tools/schedule_check.py` 的 `tool_matches` 判不出来
     ⇒ ⇒ 那条作业在调度对账里就成了「声明了但没人认领」。
  ④ plist 必须是**用户域**(落 `~/Library/LaunchAgents`)⇒ ⇒ 不需要 sudo
     ⇒ ⇒ 且 `scripts/sync_control01.sh` 里不许出现 sudo。
  ⑤ schedule.toml 的 job 必须声明 host = "control-01"。
  ⑥ 收敛脚本必须调**仓内的执行体**(`tools/sync-fleet-repo.sh`)⇒ ⇒ 不许自己另写一条
     `git pull` 路径(两套口径必然分叉 ⇒ ⇒ 闸会失效)。
  ⑦ 收敛脚本**不许**出现 `git reset --hard` / `git clean` / `git checkout .`
     ⇒ ⇒ 那三个形状会**覆盖在途改动** ⇒ ⇒ 与本机制的立身之本相反。
  ⑧ 执行体不许 `git push` / `git clean` / `rm -rf` ⇒ ⇒ 它只许改本机这一份仓。
  ⑨ 作业模板必须写明「不覆盖在途改动」⇒ ⇒ 下一个接手的人不用翻台账就知道这条边界。

用例 hermetic: 全部只读仓内文件 ⇒ ⇒ 不连任何真机、不读任何真机状态。
"""
import plistlib
import re
import sys
import tomllib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
PLIST = REPO / "hosts" / "control-01" / "launchd" / "com.fleetops.sync-fleet-repo.plist"
SCHEDULE = REPO / "config" / "schedule.toml"
DEPLOY = REPO / "scripts" / "sync_control01.sh"
ENGINE = REPO / "tools" / "sync-fleet-repo.sh"


def control01_jobs():
    with SCHEDULE.open("rb") as fh:
        data = tomllib.load(fh)
    return [j for j in data.get("job", []) if j.get("host") == "control-01"]


def rendered_plist():
    """按 scripts/sync_control01.sh 的口径渲染占位符(__HOME__ / __USER__)后解析。"""
    text = PLIST.read_text(encoding="utf-8")
    text = text.replace("__HOME__", "/Users/tester").replace("__USER__", "tester")
    return plistlib.loads(text.encode("utf-8"))


class Control01RepoSyncContractTest(unittest.TestCase):
    def setUp(self):
        self.jobs = {j["name"]: j for j in control01_jobs()}
        self.plist = rendered_plist()

    # ── ① ② Label / 周期 ────────────────────────────────────────────────
    def test_job_is_declared_for_control01(self):
        self.assertIn("sync-fleet-repo", self.jobs, "schedule.toml 里必须声明这条作业")

    def test_plist_label_matches_job_name(self):
        job = self.jobs["sync-fleet-repo"]
        self.assertEqual(self.plist["Label"], f"com.fleetops.{job['name']}")

    def test_plist_interval_matches_schedule_kind(self):
        job = self.jobs["sync-fleet-repo"]
        kind = job["kind"]
        self.assertTrue(kind.startswith("interval:"), f"kind 形态变了: {kind}")
        self.assertEqual(self.plist["StartInterval"], int(kind.split(":", 1)[1]))

    # ── ③ 工具本体可被 schedule_check 判出来 ─────────────────────────────
    def test_plist_runs_the_script_named_in_schedule_cmd(self):
        job = self.jobs["sync-fleet-repo"]
        declared = next((t for t in job["cmd"].split() if t.endswith((".py", ".sh"))), None)
        self.assertIsNotNone(declared, f"cmd 里得有脚本: {job['cmd']}")
        script_name = Path(declared).name
        args = self.plist["ProgramArguments"]
        self.assertTrue(any(Path(a).name == script_name for a in args),
                        f"plist 的 ProgramArguments {args} 里没有 {script_name}")

    def test_plist_points_at_the_repo_copy_not_a_temp_path(self):
        """必须指向**仓副本里的那个文件**⇒ ⇒ 仓更新 ⇒ ⇒ 作业自动跟着用新版本。"""
        args = self.plist["ProgramArguments"]
        target = next(a for a in args if a.endswith("sync-fleet-repo.sh"))
        self.assertIn("Project/fleet-ops/tools/", target)

    # ── ④ 用户域, 不需要 sudo ────────────────────────────────────────────
    def test_deploy_script_never_needs_sudo(self):
        body = DEPLOY.read_text(encoding="utf-8")
        self.assertNotIn("sudo ", body, "用户域作业不许要 sudo")

    def test_plist_lands_in_user_launchagents(self):
        """作业模板落点由收敛脚本决定 ⇒ ⇒ 它必须是用户域路径。"""
        body = DEPLOY.read_text(encoding="utf-8")
        self.assertIn("Library/LaunchAgents", body)
        self.assertNotIn("/Library/LaunchDaemons", body)

    # ── ⑥⑦ 收敛脚本不许另开一条会覆盖在途改动的路 ─────────────────────────
    def test_deploy_script_uses_the_repo_engine(self):
        body = DEPLOY.read_text(encoding="utf-8")
        self.assertIn("tools/sync-fleet-repo.sh", body,
                      "收敛必须走仓内执行体 ⇒ ⇒ 两套口径必然分叉")

    def test_deploy_script_never_force_overwrites(self):
        # ⚠ 只查**可执行行**: 注释里写着「不走裸 git reset --hard」是**说明**,
        #   不是命令 ⇒ ⇒ 连注释一起查会误报 ⇒ ⇒ 这里把注释行剥掉再判。
        body = "\n".join(line for line in DEPLOY.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("#"))
        for forbidden in ("git reset --hard", "git clean", "git checkout .",
                          "git checkout -- ."):
            self.assertNotIn(forbidden, body, f"收敛脚本不许执行 {forbidden}")

    # ── ⑧ 执行体的破坏性形状 ─────────────────────────────────────────────
    def test_engine_never_pushes_cleans_or_recursively_deletes(self):
        body = ENGINE.read_text(encoding="utf-8")
        for forbidden in ("git push", "git clean", "rm -rf"):
            self.assertNotIn(forbidden, body, f"执行体不许出现 {forbidden}")

    def test_engine_documents_the_in_flight_protection(self):
        body = ENGINE.read_text(encoding="utf-8")
        self.assertIn("真·在途", body)
        self.assertIn("不覆盖", body.replace("\n", ""))

    # ── ⑨ 边界写在作业模板里 ─────────────────────────────────────────────
    def test_plist_states_the_no_overwrite_boundary(self):
        text = PLIST.read_text(encoding="utf-8")
        self.assertIn("真·在途", text)
        self.assertIn("阻断", text)

    # ── ⑩ ssh 生成段「是否真的生效」必须有机器检查(§0.82 的教训)────────────
    def test_deploy_script_calls_the_ssh_config_checker(self):
        """⚠ Include 落在 Host 块内部 ⇒⇒ 整段静默失效 ⇒⇒ **不报错**
        ⇒⇒ 只看「ssh -G 有结果」会以为正常 ⇒⇒ 必须有一个**问 ssh 自己**的检查
        ⇒⇒ 对账模式必须调它 ⇒⇒ 否则这个洞会再回来(且没人知道)。"""
        body = DEPLOY.read_text(encoding="utf-8")
        self.assertIn("ssh_config_check.py", body,
                      "对账模式必须跑 ssh 生成段生效性检查")

    def test_checker_is_in_the_repo(self):
        self.assertTrue((REPO / "tools" / "ssh_config_check.py").exists())

    def test_checker_never_writes_or_adds_keys(self):
        """补键必须走**双向抓键比对**的现场动作 ⇒⇒ 检查器只**报**不**补**、不改文件。"""
        body = (REPO / "tools" / "ssh_config_check.py").read_text(encoding="utf-8")
        for forbidden in ("write_text", "unlink", ">>"):
            self.assertNotIn(forbidden, body, f"检查器不许 {forbidden}")

    # ── 附: schedule_check 能真的认出这条作业(用它的真实判据)────────────
    def test_schedule_check_tool_matches_accepts_this_plist(self):
        """拿仓内 `tools/schedule_check.py` 的真实判据跑一遍 ⇒ ⇒ 不许出现
        「声明了但判不出来」的形态(那会让这条作业在调度对账里永远喊漂移)。"""
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import schedule_check  # noqa: E402
        finally:
            sys.path.pop(0)
        job = self.jobs["sync-fleet-repo"]
        self.assertTrue(schedule_check.tool_matches(job["cmd"], self.plist, system=False),
                        "schedule_check.tool_matches 判不出来 ⇒ ⇒ 调度对账会一直喊漂移")
        expected = schedule_check.parse_kind(job["kind"])
        self.assertTrue(all(self.plist.get(k) == v for k, v in expected.items()))


if __name__ == "__main__":
    unittest.main()
