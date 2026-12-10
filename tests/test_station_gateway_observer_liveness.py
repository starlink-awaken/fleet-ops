"""第三层的**数据源**也归入机器管辖(2026-12-10, 台账 §0.52)。

背景(实测, 不是推断):
  · 站网关观测器是 24h 判据窗口的**唯一数据源** ⇒ ⇒ 它一停, 窗口就永远填不满
    ⇒ ⇒ 判据永远定不出来 ⇒ ⇒ 第三层永远上不了告警面。
  · 而「没产出」**不产生任何告警** ⇒ ⇒ 盲区自己不会喊 ⇒ ⇒ 这正是 §0.37 那次
    「8 个观测作业静默死亡」的形状。
  · 而且观测器的 cron 条目**只活在 crontab 里**, 仓里没有主人 ⇒ ⇒ 条目被删也没人喊。

⇒ ⇒ 本次用例钉住三件事:
  ① 观测器**多久没出样本**就算数据源死了(阈值落在 thresholds.toml, 不硬编码);
  ② 读不到 ≠ 活着 ⇒ ⇒ 判不了就说判不了(绝不据此说它活着);
  ③ 观测器在仓里有**归属**(config/schedule.toml 声明 + 短名单)⇒ ⇒ 条目被删会自己喊。

用例 hermetic: 全在临时目录与内存里跑 ⇒ ⇒ 不碰真实机器状态。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import drift_check  # noqa: E402
import schedule_check  # noqa: E402
import station_gateway_criterion as sgc  # noqa: E402

TZ8 = timezone(timedelta(hours=8))


def sample(ts="2026-12-11T13:35:01+0800"):
    return {"ts": ts, "gateway": "192.168.77.1", "icmp": "ok", "icmp_ms": 0.8,
            "tcp443": "ok", "tcp80": "ok", "alert": False}


class ObserverLiveness(unittest.TestCase):
    """① 数据源死了要有人喊; ② 判不了就说判不了。"""

    def test_fresh_samples_are_silent(self):
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        findings, report = drift_check.station_gateway_observer_findings(
            [sample()], max_age_min=15, now=now)
        self.assertEqual(findings, [], "样本是新的 ⇒ ⇒ 不该有 finding ⇒ ⇒ 零噪声")
        self.assertEqual(report["state"], "alive")
        self.assertAlmostEqual(report["age_min"], 2.0, places=1)

    def test_stale_samples_warn(self):
        """观测器停了 ⇒ ⇒ warn ⇒ ⇒ 「窗口永远填不满」这句话得有人喊出来。"""
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        stale = sample("2026-12-11T12:00:01+0800")  # 37 分钟前
        findings, report = drift_check.station_gateway_observer_findings(
            [stale], max_age_min=15, now=now)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warn")
        self.assertEqual(findings[0]["key"], "observer")
        self.assertIn("窗口永远填不满", findings[0]["msg"])
        self.assertEqual(report["state"], "stale")

    def test_just_under_threshold_is_silent(self):
        """⚠ 阈值边界: 恰好在阈值内 ⇒ ⇒ 不喊 ⇒ ⇒ 别让「刚好多一点」变成噪声源。"""
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        findings, _ = drift_check.station_gateway_observer_findings(
            [sample("2026-12-11T13:22:01+0800")], max_age_min=15, now=now)
        self.assertEqual(findings, [])

    def test_no_samples_warns(self):
        findings, report = drift_check.station_gateway_observer_findings([], max_age_min=15)
        self.assertEqual(len(findings), 1)
        self.assertIn("一个样本都没产出", findings[0]["msg"])
        self.assertEqual(report["state"], "no-samples")

    def test_unreadable_samples_warn_not_alive(self):
        """⚠ 读不到 ≠ 活着 ⇒ ⇒ 判不了就说判不了 ⇒ ⇒ 绝不据此说它活着。"""
        findings, report = drift_check.station_gateway_observer_findings(
            [], max_age_min=15, samples_err="FileNotFoundError: station-gateway.jsonl")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warn")
        self.assertNotEqual(report["state"], "alive")
        self.assertIn("判不了", findings[0]["msg"])

    def test_unparseable_timestamp_is_undeterminable(self):
        """ts 解析不了 ⇒ ⇒ 判不了 ⇒ ⇒ warn(不是 stale, 也不是 alive)。"""
        findings, report = drift_check.station_gateway_observer_findings(
            [sample("不是时间戳")], max_age_min=15)
        self.assertEqual(len(findings), 1)
        self.assertEqual(report["state"], "undeterminable")
        self.assertIn("绝不据此说它活着", findings[0]["msg"])

    def test_future_timestamp_is_not_alive(self):
        """⚠ 负数年龄 = 时间戳在**未来** ⇒ ⇒ 读数不可信 ⇒ ⇒ 不可判 ⇒ ⇒ 不说它活着。

        (时钟错了 / 读数被改 ⇒⇒ 都不能当成「还活着」⇒⇒ 与「读不到 ≠ 正常」同一条纪律。)
        """
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        findings, report = drift_check.station_gateway_observer_findings(
            [sample("2026-12-11T14:00:01+0800")], max_age_min=15, now=now)
        self.assertEqual(len(findings), 1)
        self.assertEqual(report["state"], "undeterminable")
        self.assertNotEqual(report["state"], "alive")
        self.assertIn("未来", findings[0]["msg"])

    def test_armed_escalates_to_crit(self):
        """⚠ 已在告警面时数据源死了 ⇒ ⇒ **crit**(告警面瞎了)⇒ ⇒ 噪声与暴露面成正比。"""
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        stale = sample("2026-12-11T12:00:01+0800")
        findings, report = drift_check.station_gateway_observer_findings(
            [stale], max_age_min=15, now=now, armed=True)
        self.assertEqual(findings[0]["severity"], "crit")
        self.assertIn("告警面**瞎了**", findings[0]["msg"])
        self.assertIs(report["armed"], True)

    def test_not_armed_is_warn(self):
        now = datetime(2026, 12, 11, 13, 37, 0, tzinfo=TZ8)
        stale = sample("2026-12-11T12:00:01+0800")
        findings, _ = drift_check.station_gateway_observer_findings(
            [stale], max_age_min=15, now=now, armed=False)
        self.assertEqual(findings[0]["severity"], "warn")

    def test_parser_is_shared_with_the_evaluator(self):
        """⚠ ts 格式真源只有一份(§0.52)⇒ ⇒ 告警侧不许各写一个 strptime。"""
        ts = "2026-12-11T13:35:01+0800"
        parsed = sgc.parse_sample_ts(ts)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.utcoffset(), timedelta(hours=8))
        self.assertIsNone(sgc.parse_sample_ts(None))
        self.assertIsNone(sgc.parse_sample_ts("2026-12-11 13:35:01"))


class ThresholdLivesInConfig(unittest.TestCase):
    """阈值不许硬编码 ⇒ ⇒ 与 fleet 的 reach.confirm 同一口径。"""

    def test_max_sample_age_is_configured(self):
        raw = drift_check.load_toml(REPO / "config" / "thresholds.toml")
        group = raw.get("station_gateway") or {}
        age = group.get("max_sample_age_min")
        self.assertIsInstance(age, int, "thresholds.toml 缺 [station_gateway].max_sample_age_min")
        self.assertGreaterEqual(age, 1)
        self.assertIsInstance(group.get("confirm"), int)

    def test_threshold_is_not_baked_into_the_source(self):
        text = (REPO / "tools" / "drift_check.py").read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
        # 默认参数里可以留个兜底, 但**不许**出现写死的 15 分钟阈值表
        self.assertNotIn("max_sample_age_min = 15", code)
        self.assertNotIn("max_sample_age_min: 15", code)


class ObserverHasAnOwner(unittest.TestCase):
    """③ 观测器在仓里有主人 ⇒ ⇒ cron 条目被删时自己会喊。"""

    def test_declared_in_schedule_toml(self):
        raw = drift_check.load_toml(REPO / "config" / "schedule.toml")
        jobs = raw.get("job", [])
        hits = [j for j in jobs if j.get("name") == "station-gateway-observer"]
        self.assertEqual(len(hits), 1, "站网关观测器没有在 config/schedule.toml 里登记 ⇒ ⇒ "
                                       "它在仓里没有主人 ⇒ ⇒ 条目被删没人喊")
        job = hits[0]
        self.assertEqual(job.get("host"), "unit-mac-03")
        self.assertEqual(job.get("domain"), "user")
        self.assertIn("station-gateway-observer.sh", job.get("cmd", ""))
        self.assertTrue(job.get("note"), "note 必须写为什么存在 ⇒ ⇒ 删任务前先读")

    def test_in_cron_backed_shortcut(self):
        """必须进短名单 ⇒ ⇒ schedule_check 才会用「crontab 里有没有它」来判健康。

        ⚠ 短名单的真源从 §0.54 起是 **config/hub-crontab.toml** ⇒ ⇒ 不再是硬编码常量
          ⇒ ⇒ 改脚本名时只有一处要改 ⇒ ⇒ 两份名单分叉的病根被去掉。
        """
        scripts, err = schedule_check.cron_backed_scripts()
        self.assertIsNone(err, f"中枢 crontab 声明清单读不到: {err}")
        self.assertIn("station-gateway-observer.sh", scripts)

    def test_crontab_line_covers_the_job(self):
        job = {"host": "me", "name": "station-gateway-observer", "domain": "user",
               "kind": "interval:300", "cmd": "sh hosts/unit-mac-03/bin/station-gateway-observer.sh"}
        findings = schedule_check.check_host(
            [job], "me", plist_loader=lambda _p: None,
            crontab_reader=lambda: ("*/5 * * * * /bin/sh "
                                     "/Users/x/Project/fleet-ops/hosts/unit-mac-03/bin/"
                                     "station-gateway-observer.sh >> /tmp/sg.log 2>&1\n"),
        )
        self.assertEqual(findings, [], "crontab 里明明有它 ⇒ ⇒ 不该报缺失")

    def test_missing_crontab_line_is_reported(self):
        """⚠ cron 条目被删 ⇒ ⇒ 必须报 schedule-missing ⇒ ⇒ 不能静默(§0.37 同族)。"""
        job = {"host": "me", "name": "station-gateway-observer", "domain": "user",
               "kind": "interval:300", "cmd": "sh hosts/unit-mac-03/bin/station-gateway-observer.sh"}
        findings = schedule_check.check_host(
            [job], "me", plist_loader=lambda _p: None,
            crontab_reader=lambda: "*/5 * * * * /bin/sh tools/cycle.sh\n",
        )
        self.assertEqual([f["kind"] for f in findings], ["schedule-missing"])


class DiskPathWiring(unittest.TestCase):
    """样本**总是**读 ⇒ ⇒ 「观测器活着吗」与「判据裁没裁」无关(§0.52)。"""

    def test_observer_checked_even_without_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir(parents=True)
            old = os.environ.get("FLEET_OPS_STATE")
            os.environ["FLEET_OPS_STATE"] = str(state)
            try:
                findings, report = drift_check.station_gateway_from_disk(confirm=2, max_age_min=15)
            finally:
                if old is None:
                    os.environ.pop("FLEET_OPS_STATE", None)
                else:
                    os.environ["FLEET_OPS_STATE"] = old
            self.assertEqual(report["state"], "undecided", "凭据不存在 ⇒ ⇒ 仍是「有意未裁定」")
            self.assertIn("observer", report)
            # 样本文件压根没有 ⇒ ⇒ 观测器没产出 ⇒ ⇒ 该喊
            self.assertEqual([f["key"] for f in findings], ["observer"])
            self.assertEqual(report["observer"]["state"], "no-samples")

    def test_missing_threshold_means_dont_judge(self):
        """⚠ 阈值读不到 ⇒ ⇒ **不判**观测器死活 ⇒ ⇒ 不能拿默认值蒙过去(读不到 ≠ 活着)。"""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir(parents=True)
            (state / "station-gateway.jsonl").write_text(
                json.dumps(sample()) + "\n", encoding="utf-8")
            old = os.environ.get("FLEET_OPS_STATE")
            os.environ["FLEET_OPS_STATE"] = str(state)
            try:
                findings, report = drift_check.station_gateway_from_disk(confirm=2, max_age_min=None)
            finally:
                if old is None:
                    os.environ.pop("FLEET_OPS_STATE", None)
                else:
                    os.environ["FLEET_OPS_STATE"] = old
            self.assertEqual(report["observer"]["state"], "no-threshold")
            self.assertEqual([f["key"] for f in findings], ["threshold"])
            self.assertEqual(findings[0]["severity"], "warn")


if __name__ == "__main__":
    unittest.main()
