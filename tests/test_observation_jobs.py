"""中枢观测作业「确保在跑」执行器 + 它防住的迁移漏洞(2026-12-10, 台账 §0.37)。

背景: 2026-12-09 中枢从 LaunchAgent 改 cron 驱动(脱离 GUI 登录会话依赖), 但 cron 里
只搬了采集/同步/看门狗六项 ⇒ ⇒ 8 个 com.fleetops.* 观测作业既不在 cron 也没被加载
⇒ ⇒ 自然漂移成对证据 / M4 父节点观测 / 模型归档完整性 / LM Studio 三件套保活
全部静默死亡 ⇒ ⇒ 而且「没产出」不产生告警 ⇒ ⇒ 盲区自己不会喊。

⇒ ⇒ hosts/unit-mac-03/bin/ensure-observation-jobs.sh 把这批作业做成一张**作业表**,
cron 统一调它 ⇒ ⇒ 并且:
  ① 长驻作业只在没在跑时拉起(不会重复拉起);
  ② lmstudio-service 拉起前必须确认 127.0.0.1:7890 代理在听(fail-closed, 免踩
     台账 §0.17 记过的「死代理」坑);
  ③ **豁免表带理由** —— 仓内每个 com.fleetops.*.plist 要么在作业表里, 要么在豁免表里
     且写明理由 ⇒ ⇒ 「迁移漏作业」以后由本用例自己喊, 不靠人记得。

用例 hermetic: 只读仓内文件 + 只跑脚本的 --plan(纯打印, 不碰机器状态)。
"""
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hawkui"))

import drift_check  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "hosts" / "unit-mac-03" / "bin" / "ensure-observation-jobs.sh"
PLIST_DIR = REPO / "hosts" / "unit-mac-03" / "launchd"


def plan():
    out = subprocess.run(["/bin/sh", str(SCRIPT), "--plan"],
                         capture_output=True, text=True, check=True)
    jobs, excluded = [], []
    mode = None
    for line in out.stdout.splitlines():
        if line.startswith("#JOBS"):
            mode = "jobs"
            continue
        if line.startswith("#EXCLUDED"):
            mode = "excluded"
            continue
        if not line.strip():
            continue
        (jobs if mode == "jobs" else excluded).append(line)
    return jobs, excluded


class ObservationJobsPlan(unittest.TestCase):
    def test_script_exists_and_is_posix_sh(self):
        self.assertTrue(SCRIPT.exists(), f"缺脚本: {SCRIPT}")
        first = SCRIPT.read_text().splitlines()[0]
        self.assertEqual(first, "#!/bin/sh", "必须是 POSIX sh(#!/bin/sh), 不用 bash 语法")
        subprocess.run(["/bin/sh", "-n", str(SCRIPT)], check=True)

    def test_no_tab_characters(self):
        self.assertNotIn("\t", SCRIPT.read_text(), "仓内脚本约定: 无 tab")

    def test_every_repo_plist_is_covered_or_explicitly_excluded(self):
        """★ 本文件的核心契约: 仓内每个 com.fleetops.*.plist 都必须有归属。"""
        jobs, excluded = plan()
        covered = {line.split("|", 1)[0] for line in jobs}
        skip = {line.split("|", 1)[0]: line.split("|", 1)[1] for line in excluded}
        plists = {p.stem for p in PLIST_DIR.glob("com.fleetops.*.plist")
                  if not p.name.endswith(".bak") and ".bak-" not in p.name}
        self.assertTrue(plists, "仓内 launchd/ 下没找到 com.fleetops.*.plist")
        missing = sorted(plists - covered - set(skip))
        self.assertEqual(missing, [], f"这些 LaunchAgent 既不在作业表、也不在豁免表: {missing}")
        for name, reason in skip.items():
            self.assertTrue(reason.strip(), f"豁免 {name} 没写理由 —— 不许留空")

    def test_expected_jobs_present(self):
        jobs, _ = plan()
        names = {line.split("|", 1)[0] for line in jobs}
        for expected in ("com.fleetops.lm-drift-pair", "com.fleetops.lmstudio-resident-guard",
                         "com.fleetops.m4-controlplane-parent-observe",
                         "com.fleetops.m4-model-archive-integrity",
                         "com.fleetops.lmstudio-ensure-loop", "com.fleetops.lmstudio-service"):
            self.assertIn(expected, names)

    def test_daemons_have_liveness_pattern(self):
        """daemon 必须给存活判定模式, 否则 cron 每次都会重复拉起。"""
        jobs, _ = plan()
        for line in jobs:
            f = line.split("|")
            if f[1] == "daemon":
                self.assertTrue(f[2].strip(), f"{f[0]} 是 daemon 却没给存活判定模式")
            else:
                self.assertEqual(f[1], "oneshot", f"{f[0]} 的 kind 只能是 oneshot/daemon")

    def test_lmstudio_service_requires_proxy(self):
        """lmstudio-service 拉起前必须确认 7890 在听(死代理坑, 台账 §0.17)。"""
        jobs, _ = plan()
        row = next(line.split("|") for line in jobs if line.startswith("com.fleetops.lmstudio-service|"))
        self.assertEqual(row[6], "1", "lmstudio-service 必须带 needs_proxy=1")
        others = [line.split("|") for line in jobs
                  if not line.startswith("com.fleetops.lmstudio-service|")]
        for row in others:
            self.assertEqual(row[6], "0", f"{row[0]} 不该带 needs_proxy")

    def test_one_shot_jobs_do_not_use_nohup_backgrounding(self):
        """一次性作业不该后台化(否则 cron 收不到退出码)。"""
        jobs, _ = plan()
        for line in jobs:
            f = line.split("|")
            if f[1] == "oneshot":
                self.assertNotIn("&", f[3], f"{f[0]} 的启动命令里不该有 &")

    def test_no_inline_credentials(self):
        """仓内脚本不得硬编码凭据(凭据一律从 .secrets/ 读)。"""
        text = SCRIPT.read_text().lower()
        for word in ("password=", "api_key=", "secret=", "token=", "passphrase"):
            self.assertNotIn(word, text, f"脚本里出现疑似凭据字面量: {word}")


class ObsJobsContract(unittest.TestCase):
    """drift_check 的「obs-jobs」检查项: 中枢上装着的作业都要有归属。"""

    def manifest(self):
        text = SCRIPT.read_text()
        return drift_check.parse_obs_jobs_manifest(text)

    def test_manifest_parses(self):
        jobs, excluded = self.manifest()
        self.assertTrue(jobs, "作业表解析不出来")
        self.assertTrue(excluded, "豁免表解析不出来")
        self.assertEqual(len(jobs), 6)
        for label, row in jobs.items():
            self.assertTrue(label.startswith("com.fleetops."), f"作业名应是完整 label: {label}")
            self.assertIn(row["kind"], ("oneshot", "daemon"))
        for label, reason in excluded.items():
            self.assertTrue(label.startswith("com.fleetops."))
            self.assertTrue(reason.strip())

    def test_installed_without_disposition_is_crit(self):
        """装了却没归属 ⇒ ⇒ crit(没人管它)。"""
        jobs, excluded = self.manifest()
        f = drift_check.obs_jobs_findings(["com.fleetops.lm-drift-pair", "com.fleetops.new-job"],
                                          jobs, excluded)
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "com.fleetops.new-job")
        self.assertEqual(f[0]["severity"], "crit")

    def test_known_labels_are_quiet(self):
        jobs, excluded = self.manifest()
        installed = sorted(set(jobs) | set(excluded))
        self.assertEqual(drift_check.obs_jobs_findings(installed, jobs, excluded), [])

    def test_excluded_without_reason_is_warn(self):
        jobs, excluded = self.manifest()
        f = drift_check.obs_jobs_findings(["com.fleetops.cycle"], jobs, {"com.fleetops.cycle": "  "})
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "warn")

    def test_manifest_read_error_is_crit_not_silence(self):
        """清单读不到 ⇒ ⇒ 报「不可判定」(crit), 不报「一致」。"""
        f = drift_check.obs_jobs_findings(["com.fleetops.anything"], {}, {}, "OSError: boom")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "manifest")
        self.assertEqual(f[0]["severity"], "crit")


if __name__ == "__main__":
    unittest.main()
