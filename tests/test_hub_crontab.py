"""中枢 crontab 声明化的契约测试(2026-12-10, 台账 §0.54)。

⚠ 为什么要有这个工具(实测):
  中枢 crontab 有 **13 条**条目, 仓里原本只有 3 条有主人 ⇒ ⇒ 4 条完全没人管
  ⇒ ⇒ 条目被删/被改/换盘重装时**没有任何东西会喊**⇒ ⇒ 与 §0.37「8 个观测作业静默
  死亡」同形 ⇒ ⇒ 站网关观测器的条目更是只活在 crontab 里 ⇒ ⇒ 重装就会丢。

契约(逐条钉住):
  ① **只增不减**: 清单外的行(PATH= 那些、别人加的)**原样保留**⇒ ⇒ 不接管别人的行。
  ② 按「命令身份」**就地替换** ⇒ ⇒ 绝不追加第二条(否则同一条作业跑两遍!)。
  ③ 实机**顺序**保持不变 ⇒ ⇒ 只有缺失的条目才追加到末尾 ⇒ ⇒ diff 最小。
  ④ 装之前**先备份** ⇒ ⇒ 可回滚; 备份写不进去 ⇒ ⇒ **拒绝安装**(不假装成功)。
  ⑤ **幂等**: 已是声明形态 ⇒ ⇒ 一行不动 ⇒ ⇒ 连跑两次第二次零副作用。
  ⑥ 读不到 crontab ⇒ ⇒ 报「不可判定」(退出码 2), **绝不**报「一致」(读不到 ≠ 没有)。
  ⑦ 清单形态非法(缺字段 / schedule 不是五段 / id 重复)⇒ ⇒ **直接报错**, 不带病运行。

用例 hermetic: 全在临时目录与内存里跑 ⇒ ⇒ 不碰真实 crontab。
"""
import json
import os
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import hub_crontab as hc  # noqa: E402

HOME = Path("/Users/tester")
REPO_PATH = Path("/Users/tester/Project/fleet-ops")

# ⚠ 中枢(unit-mac-03)与 MBP 上**同一个仓路径**(2026-12-11 实测)
#   ⇒ ⇒ 声明清单里的 $REPO 展开后在两台机器上一致 ⇒ ⇒ 一份清单两处通用。
HUB_REPO = Path("/Users/xiamingxing/Project/fleet-ops")
HUB_HOME = Path("/Users/xiamingxing")

LIVE = """PATH=/Users/tester/.local/bin:/opt/homebrew/bin:/usr/bin:/bin
# 一条注释
*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/cycle.sh >> /Users/tester/Library/Logs/fleet-ops/cycle.log 2>&1
*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/sync-fleet-inventory.sh >/dev/null 2>&1
* * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/watchdog-ops-hub.sh >/dev/null 2>&1
*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/hosts/unit-mac-03/bin/station-gateway-observer.sh >> /Users/tester/Library/Logs/fleet-ops/station-gateway.log 2>&1
"""


def entry(name, schedule="*/5 * * * *", command=None, redirect=">/dev/null 2>&1"):
    return {"name": name, "schedule": schedule,
            "command": command or f"/bin/sh $REPO/tools/{name}.sh",
            "redirect": redirect, "note": "测试用"}


class Manifest(unittest.TestCase):
    """⑦ 清单形态非法 ⇒ ⇒ 直接报错。"""

    def test_real_manifest_loads(self):
        entries = hc.load_entries()
        # 条目数是**钉住的快照**, 不是"至少": 清单多一条少一条都意味着有 cron 条目
        # 没人管或清单凭空多一条。改动清单时必须同步改这里, 并在 commit message 写明
        # 新增/删除的是哪几条(2026-12-15 由 15 改 19: L4 主备工作线新增
        # selfcheck / serve-guard / standby-uptime / vip-guard 四条, 旧 15 条全在)。
        # 2026-12-17 由 19 改 20: 新增 model-fleet 相关条目后清单为 20 条
        # (清单为准, 实机 crontab 同步核对)。
        # 2026-12-17 由 20 改 21: 74695d2 新增 backup-bundles 条目(每日 03:17
        # git bundle 备份+verify), 同时清掉 run-selfcheck / service_inventory --write
        # 两条重复 ⇒ 净 20→21。清单为准, 实机 crontab 同步核对。
        # 2026-12-17 再由 21 改回 20: bb0bee5 把 backup-bundles cron 移回本机
        # (中枢该条目无效), 清单删去该块 ⇒ 净 21→20。清单为准。
        # 2026-12-30 由 20 改 22: 新增 fleet-log-rotate(每日日志原地轮转，补登记已上线行)
        # 与 sync-fleet-repo(每30min全仓周期同步，此前无调度入口致HEAD停滞13天)两条。
        # 2026-12-31 由 22 改 23: 新增 sync-standby-uptime-cache(补 unit-ops-01 /v1/standby 缺失的数据文件)。
        self.assertEqual(len(entries), 23, "中枢 crontab 的 23 条都必须在清单里")
        names = {e["name"] for e in entries}
        for must in ("cycle", "sync-fleet-inventory", "sync-genesis-data", "watchdog-ops-hub",
                     "slo_monitor", "daily-report", "station-gateway-observer",
                     "service-inventory", "task-inventory",
                     "fleet-log-rotate", "sync-fleet-repo", "sync-standby-uptime-cache"):
            self.assertIn(must, names, f"{must} 没有在清单里 ⇒ ⇒ 它的 cron 条目没人管")

    def test_fleet_log_rotate_uses_single_standard_rotate_logs_entry(self):
        entries = hc.load_entries()
        rot = [e for e in entries if e["name"] == "fleet-log-rotate"]
        self.assertEqual(len(rot), 1)
        self.assertIn("run-rotate-logs.sh", rot[0]["command"])
        self.assertNotIn("fleet_log_rotate.py", rot[0]["command"])

    def test_missing_field_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.toml"
            p.write_text('[[entry]]\nname = "x"\nschedule = "*/5 * * * *"\ncommand = "c"\n',
                         encoding="utf-8")
            with self.assertRaises(ValueError):
                hc.load_entries(p)

    def test_bad_schedule_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.toml"
            p.write_text('[[entry]]\nname = "x"\nschedule = "*/5 * * *"\ncommand = "c"\n'
                         'redirect = "> /dev/null"\nnote = "n"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                hc.load_entries(p)

    def test_duplicate_id_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.toml"
            body = ('[[entry]]\nname = "x"\nschedule = "*/5 * * * *"\ncommand = "c"\n'
                    'redirect = "> /dev/null"\nnote = "n"\n')
            p.write_text(body + body, encoding="utf-8")
            with self.assertRaises(ValueError):
                hc.load_entries(p)


class Rendering(unittest.TestCase):
    """渲染必须与实机**逐字相同** ⇒ ⇒ command 与 redirect 都要展开。"""

    def test_both_command_and_redirect_are_expanded(self):
        e = entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                  redirect=">> $HOME/Library/Logs/fleet-ops/cycle.log 2>&1")
        want = ("*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/cycle.sh "
                ">> /Users/tester/Library/Logs/fleet-ops/cycle.log 2>&1")
        self.assertEqual(hc.render(e, REPO_PATH, HOME), want)

    def test_body_of_strips_the_schedule(self):
        line = ("*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/cycle.sh "
                ">> /Users/tester/Library/Logs/fleet-ops/cycle.log 2>&1")
        self.assertTrue(hc.body_of(line).startswith("/bin/sh"))
        self.assertNotIn("*/5", hc.body_of(line))


class DiffAndBuild(unittest.TestCase):
    """①③ 只增不减 / 就地替换 / 顺序不变。"""

    def _entries(self):
        return [
            entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                  redirect=">> $HOME/Library/Logs/fleet-ops/cycle.log 2>&1"),
            entry("sync-fleet-inventory", command="/bin/sh $REPO/tools/sync-fleet-inventory.sh"),
            entry("watchdog-ops-hub", schedule="* * * * *",
                  command="/bin/sh $REPO/tools/watchdog-ops-hub.sh"),
            entry("station-gateway-observer",
                  command="/bin/sh $REPO/hosts/unit-mac-03/bin/station-gateway-observer.sh",
                  redirect=">> $HOME/Library/Logs/fleet-ops/station-gateway.log 2>&1"),
        ]

    def test_live_matching_manifest_is_clean(self):
        d = hc.diff(self._entries(), LIVE, REPO_PATH, HOME)
        self.assertEqual(d["missing"], [])
        self.assertEqual(d["mismatched"], [])
        self.assertEqual(d["undeclared"], [])
        self.assertEqual(len(d["ok"]), 4)

    def test_missing_entry_is_reported(self):
        # ⚠ 语义: 「missing」= 声明了但实机没有; 实机**多出来**的进「undeclared」
        d = hc.diff(self._entries()[:1], LIVE, REPO_PATH, HOME)
        self.assertEqual(d["missing"], [])
        self.assertEqual(len(d["undeclared"]), 3,
                         "实机多出的三条 ⇒ ⇒ 仓里没有主人 ⇒ ⇒ 必须报出来")

    def test_undeclared_live_entry_is_reported(self):
        """⚠ 实机在跑、仓里没登记 ⇒ ⇒ 报「无主」⇒ ⇒ 这正是本轮要治的病。

        (中枢 crontab 曾有 4 条完全没人管 ⇒ ⇒ 装得上、删了也没人喊。)
        """
        extra = LIVE + "17 3 * * * /bin/sh /opt/other/thing.sh >/dev/null 2>&1\n"
        d = hc.diff(self._entries(), extra, REPO_PATH, HOME)
        self.assertEqual(len(d["undeclared"]), 1)
        self.assertIn("/opt/other/thing.sh", d["undeclared"][0]["line"])

    def test_altered_schedule_is_mismatched_not_missing(self):
        """⚠ 调度被改过 ⇒ ⇒ 判「不符」⇒ ⇒ 不是「缺失」⇒ ⇒ 修复动作是替换不是追加。"""
        altered = LIVE.replace("* * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/watchdog-ops-hub.sh",
                               "*/2 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/watchdog-ops-hub.sh")
        d = hc.diff(self._entries(), altered, REPO_PATH, HOME)
        self.assertEqual(d["missing"], [])
        self.assertEqual(d["undeclared"], [])
        self.assertEqual([m["name"] for m in d["mismatched"]], ["watchdog-ops-hub"])

    def test_build_is_idempotent(self):
        text, changes = hc.build(self._entries(), LIVE, REPO_PATH, HOME)
        self.assertEqual(changes, [])
        self.assertEqual(text, LIVE)

    def test_build_keeps_unmanaged_lines(self):
        extra = LIVE + "17 3 * * * /bin/sh /opt/other/thing.sh >/dev/null 2>&1\n"
        text, changes = hc.build(self._entries(), extra, REPO_PATH, HOME)
        self.assertIn("/opt/other/thing.sh", text, "清单外的行必须原样保留")
        self.assertIn("PATH=/Users/tester/.local/bin", text)
        self.assertIn("# 一条注释", text)

    def test_build_replaces_in_place_without_duplicating(self):
        """⚠ 替换必须**就地** ⇒ ⇒ 同一条作业绝不出现两行(那会跑两遍!)。"""
        altered = LIVE.replace("* * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/watchdog-ops-hub.sh",
                               "*/2 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/watchdog-ops-hub.sh")
        text, changes = hc.build(self._entries(), altered, REPO_PATH, HOME)
        self.assertEqual([c["action"] for c in changes], ["replaced"])
        self.assertEqual(text.count("tools/watchdog-ops-hub.sh"), 1,
                         "同一条作业出现两行 ⇒ ⇒ 会跑两遍 ⇒ ⇒ 绝不允许")

    def test_build_appends_missing_at_the_end(self):
        short = "\n".join(LIVE.splitlines()[:3]) + "\n"
        text, changes = hc.build(self._entries(), short, REPO_PATH, HOME)
        added = [c["name"] for c in changes if c["action"] == "added"]
        self.assertEqual(added, ["sync-fleet-inventory", "watchdog-ops-hub",
                                 "station-gateway-observer"])
        self.assertTrue(text.rstrip().endswith("station-gateway.log 2>&1"),
                        "缺失的条目追加到末尾 ⇒ ⇒ 实机原有顺序不变")

    def test_env_assignment_line_is_not_a_job(self):
        keep, managed = hc.split_lines(LIVE)
        self.assertEqual(len(managed), 4, "PATH= 那一行不是作业 ⇒ ⇒ 不能被当作业接管")
        self.assertTrue(any("PATH=" in line for line in keep))

    def test_build_keeps_comments_and_blank_lines_in_place(self):
        """⚠ 实机的**原样**必须保留: 注释、空行、PATH= 行都留在原位。

        (2026-12-10 自审抓到: 先把非作业行全部堆到前面, 再堆作业行 ⇒⇒
         crontab 里操作员写的说明会被挪到最上面 ⇒⇒ diff 不最小 ⇒⇒ 不可接受。)
        """
        text, changes = hc.build(self._entries(), LIVE, REPO_PATH, HOME)
        self.assertEqual(changes, [])
        self.assertEqual(text, LIVE, "没有变更时 ⇒ ⇒ 输出必须与实机逐字相同")
        self.assertLess(text.index("# 一条注释"), text.index("tools/cycle.sh"),
                        "注释必须留在它原来的作业之前 ⇒ ⇒ 不能被挪到文件头")

    def test_build_keeps_order_when_appending(self):
        """⚠ 只追加缺失的 ⇒ ⇒ 追加到末尾 ⇒ ⇒ 前面的行一律不动。"""
        short = "\n".join(LIVE.splitlines()[:3]) + "\n"
        text, changes = hc.build(self._entries(), short, REPO_PATH, HOME)
        self.assertTrue(text.startswith("\n".join(LIVE.splitlines()[:3]) + "\n"),
                        "已有部分必须逐字不动 ⇒ ⇒ 只在末尾追加")

    def test_at_reboot_line_is_not_taken_over(self):
        """⚠ `@reboot` 这类特殊调度不是五段表达式 ⇒ ⇒ 不按作业身份接管。"""
        extra = "@reboot /bin/sh /opt/other/thing.sh\n" + LIVE
        keep, managed = hc.split_lines(extra)
        self.assertTrue(any(line.startswith("@reboot") for line in keep))
        self.assertFalse(any("@reboot" in line for line in managed))
        d = hc.diff(self._entries(), extra, REPO_PATH, HOME)
        self.assertEqual(d["undeclared"], [],
                         "@reboot 行不是托管作业 ⇒ ⇒ 不该报「无主」")

    def test_duplicated_live_entry_is_reported(self):
        """⚠ 同一条作业在实机出现两次 ⇒ ⇒ 它会**跑两遍** ⇒ ⇒ 必须报出来。

        (这正是「就地替换而不追加第二条」要防的后果 ⇒⇒ 看见了才能治。)
        """
        dup = LIVE + "*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/cycle.sh " \
                     ">> /Users/tester/Library/Logs/fleet-ops/cycle.log 2>&1\n"
        d = hc.diff(self._entries(), dup, REPO_PATH, HOME)
        self.assertEqual([x["name"] for x in d["duplicated"]], ["cycle"])
        self.assertEqual(d["duplicated"][0]["count"], 2)

    def test_build_collapses_duplicates(self):
        """⚠⚠ 安装器必须把重复行**收敛回一条** ⇒ ⇒ 否则装完它还是跑两遍。"""
        dup = LIVE + "*/5 * * * * /bin/sh /Users/tester/Project/fleet-ops/tools/cycle.sh " \
                     ">> /Users/tester/Library/Logs/fleet-ops/cycle.log 2>&1\n"
        text, changes = hc.build(self._entries(), dup, REPO_PATH, HOME)
        self.assertEqual(text.count("tools/cycle.sh"), 1,
                         "重复行必须被收掉 ⇒ ⇒ 否则这条作业会跑两遍")
        self.assertEqual([c["action"] for c in changes], ["removed-duplicate"])


class NewDeclaredEntries(unittest.TestCase):
    """2026-12-11 增补: 并发会话当天装到中枢 crontab 的两条对账作业。

    ⚠ 为什么要有这组用例(实测, 不是推断):
      这两条(service_inventory 每 30 分钟 / task_inventory 每 10 分钟)**在中枢 crontab 里
      跑着**, 但仓里没有主人 ⇒ ⇒ 被 hub-crontab 双向对账报成 `undeclared`(warn)
      ⇒ ⇒ 换盘重装时没人装回去、被人删掉也没人喊 ⇒ ⇒ 与 §0.54「4 条完全没人管」同病。
      ⇒ ⇒ 现在登记进清单 ⇒ ⇒ 契约必须钉住「渲染结果与**实机那一行逐字相同**」
      ⇒ ⇒ 否则对账会变成永远漂移(声明了却对不上), 那比不声明还糟。
    """

    # ⚠ 实机形态照抄中枢 crontab(2026-12-11 11:29 实测, 行 52 / 行 54)
    LIVE_SERVICE = ("*/30 * * * * cd /Users/xiamingxing/Project/fleet-ops && "
                    "/opt/homebrew/bin/python3.13 tools/service_inventory.py --write "
                    ">/dev/null 2>&1")
    LIVE_TASK = ("*/10 * * * * cd /Users/xiamingxing/Project/fleet-ops && "
                 "/opt/homebrew/bin/python3.13 tools/task_inventory.py --write "
                 ">/dev/null 2>&1")

    def _entry(self, name):
        entries = {e["name"]: e for e in hc.load_entries()}
        self.assertIn(name, entries, f"{name} 没在清单里 ⇒ ⇒ 它的 cron 条目没人管")
        return entries[name]

    def test_service_inventory_renders_to_the_live_line(self):
        e = self._entry("service-inventory")
        self.assertEqual(hc.render(e, HUB_REPO, HUB_HOME), self.LIVE_SERVICE)

    def test_task_inventory_renders_to_the_live_line(self):
        e = self._entry("task-inventory")
        self.assertEqual(hc.render(e, HUB_REPO, HUB_HOME), self.LIVE_TASK)

    def test_declared_entries_reconcile_clean_against_live_lines(self):
        entries = [self._entry("service-inventory"), self._entry("task-inventory")]
        live = self.LIVE_SERVICE + "\n" + self.LIVE_TASK + "\n"
        d = hc.diff(entries, live, HUB_REPO, HUB_HOME)
        self.assertEqual(d["missing"], [])
        self.assertEqual(d["mismatched"], [])
        self.assertEqual(d["undeclared"], [])
        self.assertEqual(len(d["ok"]), 2)

    def test_dated_one_time_entry_is_still_not_declared(self):
        """⚠ 带日期的一次性作业**刻意不声明**(台账 §0.78)。

        它只会在 2026-12-11 13:36 跑一次 ⇒ ⇒ 声明进调度真源等于要求换机时装一条死作业。
        ⇒ ⇒ 跑完直接删实机那行 ⇒ ⇒ `undeclared` 告警自愈。
        """
        names = {e["name"] for e in hc.load_entries()}
        for forbidden in ("station-gateway-closeout", "closeout"):
            self.assertNotIn(forbidden, names,
                             "一次性作业不该进调度真源 ⇒ ⇒ 换机时装死作业")


class ScriptNames(unittest.TestCase):
    """⚠ 抽脚本名时必须排掉解释器 ⇒⇒ 否则 "/bin/sh x.sh" 会被抽成 "sh"。"""

    def test_interpreter_is_skipped(self):
        self.assertEqual(hc.script_names("/bin/sh /repo/tools/cycle.sh"), ["cycle.sh"])

    def test_uv_script_form(self):
        self.assertEqual(
            hc.script_names("$HOME/.local/bin/uv run --script /repo/tools/daily_report.py"),
            ["daily_report.py"])

    def test_python_venv_form(self):
        self.assertEqual(
            hc.script_names("/repo/.venv-obs/bin/python /repo/tools/slo_monitor.py"),
            ["slo_monitor.py"])


class InstallSafety(unittest.TestCase):
    """④ 备份先行 / 备份写不进去 ⇒ ⇒ 拒绝安装。"""

    @staticmethod
    def _recorder():
        """⚠ 假的 crontab 写入器 ⇒ ⇒ 单测**绝不**碰本机 crontab。"""
        seen = []

        def writer(text):
            seen.append(text)
            return 0, ""
        return writer, seen

    def test_backup_written_before_install(self):
        # ⚠ 条目必须与实机**不同** ⇒ ⇒ 才会产生变更 ⇒ ⇒ 才会备份
        entries = [entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                         redirect=">> $HOME/Library/Logs/fleet-ops/cycle-NEW.log 2>&1")]
        writer, seen = self._recorder()
        with tempfile.TemporaryDirectory() as tmp:
            backup_dir = Path(tmp) / "backups"
            changes, backup, err = hc.install(entries, LIVE, REPO_PATH, HOME, backup_dir,
                                              writer=writer)
            self.assertIsNone(err)
            self.assertEqual(len(changes), 1)
            self.assertIsNotNone(backup)
            self.assertTrue(Path(backup).exists(), "备份没落盘 ⇒ ⇒ 不许装")
            self.assertIn("cycle.sh", Path(backup).read_text(encoding="utf-8"))
            self.assertEqual(len(seen), 1, "装了就必须写一次 crontab")
            self.assertIn("cycle-NEW.log", seen[0])

    def test_no_changes_means_no_backup_and_no_write(self):
        """⑤ 幂等 ⇒ ⇒ 已是声明形态 ⇒ ⇒ 一行不动 ⇒ ⇒ 连备份都不留。"""
        entries = [
            entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                  redirect=">> $HOME/Library/Logs/fleet-ops/cycle.log 2>&1"),
            entry("sync-fleet-inventory", command="/bin/sh $REPO/tools/sync-fleet-inventory.sh"),
            entry("watchdog-ops-hub", schedule="* * * * *",
                  command="/bin/sh $REPO/tools/watchdog-ops-hub.sh"),
            entry("station-gateway-observer",
                  command="/bin/sh $REPO/hosts/unit-mac-03/bin/station-gateway-observer.sh",
                  redirect=">> $HOME/Library/Logs/fleet-ops/station-gateway.log 2>&1"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            backup_dir = Path(tmp) / "backups"
            changes, backup, err = hc.install(entries, LIVE, REPO_PATH, HOME, backup_dir)
            self.assertIsNone(err)
            self.assertEqual(changes, [])
            self.assertIsNone(backup)
            self.assertFalse(backup_dir.exists(), "没变更却留了备份 ⇒ ⇒ 不是幂等")

    def test_backup_failure_refuses_install(self):
        # ⚠ 条目必须与实机**不同** ⇒ ⇒ 才会产生变更 ⇒ ⇒ 才会走到备份那一步
        entries = [entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                         redirect=">> $HOME/Library/Logs/fleet-ops/cycle-NEW.log 2>&1")]
        with tempfile.TemporaryDirectory() as tmp:
            blocked = Path(tmp) / "not-a-dir"
            blocked.write_text("x", encoding="utf-8")
            changes, backup, err = hc.install(entries, LIVE, REPO_PATH, HOME, blocked)
            self.assertEqual(changes, [])
            self.assertIsNone(backup)
            self.assertIsNotNone(err)
            self.assertIn("备份", err, "备份写不进去 ⇒ ⇒ 必须报出来 ⇒ ⇒ 拒绝装")

    def test_cli_fails_closed_when_backup_cannot_be_written(self):
        """⚠⚠ CLI 层必须**非 0 退出** ⇒⇒ 否则脚本/CI 会以为装上了(假成功)。

        (2026-12-10 自审抓到: 旧接口把「错误描述」塞进 backup 字段 ⇒⇒
         main() 把它当备份路径打印「✅ 已装 0 条」并返回 0 ⇒⇒ 假成功。)
        """
        import io
        import contextlib
        entries = [entry("cycle", command="/bin/sh $REPO/tools/cycle.sh",
                         redirect=">> $HOME/Library/Logs/fleet-ops/cycle-NEW.log 2>&1")]
        real_install = hc.install
        real_read = hc.read_crontab
        real_argv = sys.argv
        try:
            hc.install = lambda *a, **k: ([], None, "备份写不进去: 演练")
            hc.read_crontab = lambda: (LIVE, None)
            sys.argv = ["hub_crontab.py", "--install"]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hc.main()
        finally:
            hc.install = real_install
            hc.read_crontab = real_read
            sys.argv = real_argv
        self.assertEqual(rc, 2, "装失败必须非 0 退出 ⇒ ⇒ 绝不许假成功")
        self.assertIn("备份", err.getvalue())


class ReadCrontab(unittest.TestCase):
    """⑥ 读不到 ⇒ ⇒ 不可判定, 绝不报「一致」。"""

    def test_missing_binary_is_error(self):
        import subprocess as sp
        real = sp.run
        try:
            sp.run = lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("no crontab"))
            text, err = hc.read_crontab()
        finally:
            sp.run = real
        self.assertEqual(text, "")
        self.assertIsNotNone(err)


if __name__ == "__main__":
    unittest.main()
