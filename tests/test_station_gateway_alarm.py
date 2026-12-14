"""第三层的**告警面**: 「站网关不可达」只由**可复核的判据凭据**放行(2026-12-10, 台账 §0.50)。

⚠ 这套契约的要点是「**关着比开着安全**」(§0.32 同族教训: 判据选错 = 全站假 down):
  ① **凭据不存在** = 判据尚未裁定 ⇒ ⇒ **不报 finding**(零噪声), 但报告里写明
     「站网关状态未纳入告警面」⇒ ⇒ 不许让人误以为「站网关正常」。
  ② **凭据存在但证据不足** ⇒ ⇒ warn(明确说「未纳入告警面」)⇒ ⇒ 不能悄悄失效。
  ③ **凭据有效 + 连续 confirm 个样本都不可达** ⇒ ⇒ 才报 crit。
  ④ **单次抖动不算不可达** ⇒ ⇒ 与 fleet 的 reach.confirm 同一口径。
  ⑤ **读不到 ≠ 正常**: 样本读不到 / 口径不可判定 ⇒ ⇒ warn, 绝不报「可达」。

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

import station_gateway_criterion as sgc  # noqa: E402

try:
    import drift_check  # noqa: E402
except ImportError:  # pragma: no cover
    drift_check = None


def good_artifact(**over):
    art = {
        "decided_at": "2026-12-11T05:35:12+08:00",
        "criterion": "conjunction",
        "label": "并集(icmp∧tcp443∧tcp80 全一致)",
        "criteria": ["icmp", "tcp443", "tcp80"],
        "evidence": {
            "window_hours": 24.03,
            "samples": 288,
            "rehearsal_verdict": "proven",
            "rehearsal_detects": ["icmp", "tcp443", "tcp80"],
            "source": "/tmp/station-gateway.jsonl",
        },
    }
    art.update(over)
    return art


# ⚠ 用例钉死的「现在」⇒ ⇒ 观测器新鲜度不依赖墙钟(§0.52)
NOW = datetime(2026, 12, 11, 13, 40, 0, tzinfo=timezone(timedelta(hours=8)))


def sample(icmp="ok", tcp443="ok", tcp80="ok", ts="2026-12-11T13:35:00+0800"):
    return {"ts": ts, "gateway": "192.168.77.1", "icmp": icmp, "tcp443": tcp443,
            "tcp80": tcp80, "alert": False}


class DecisionCredential(unittest.TestCase):
    """凭据必须自带证据 ⇒ ⇒ 复核不过就开不了告警。"""

    def test_valid_conjunction_credential(self):
        ok, why = sgc.validate_decision(good_artifact())
        self.assertTrue(ok, why)

    def test_valid_single_criterion_credential(self):
        art = good_artifact(criterion="icmp", label="icmp", criteria=["icmp"],
                            evidence={"window_hours": 24.0, "samples": 100,
                                      "rehearsal_verdict": "proven",
                                      "rehearsal_detects": ["icmp"], "source": "x"})
        ok, why = sgc.validate_decision(art)
        self.assertTrue(ok, why)

    def test_short_window_is_refused(self):
        art = good_artifact(evidence={"window_hours": 3.0, "samples": 288,
                                      "rehearsal_verdict": "proven",
                                      "rehearsal_detects": ["icmp", "tcp443", "tcp80"],
                                      "source": "x"})
        ok, why = sgc.validate_decision(art)
        self.assertFalse(ok)
        self.assertIn("窗口", why)

    def test_too_few_samples_is_refused(self):
        art = good_artifact(evidence={"window_hours": 24.0, "samples": 10,
                                      "rehearsal_verdict": "proven",
                                      "rehearsal_detects": ["icmp", "tcp443", "tcp80"],
                                      "source": "x"})
        ok, why = sgc.validate_decision(art)
        self.assertFalse(ok)
        self.assertIn("样本数", why)

    def test_unproven_rehearsal_is_refused(self):
        art = good_artifact(evidence={"window_hours": 24.0, "samples": 288,
                                      "rehearsal_verdict": "invalid",
                                      "rehearsal_detects": [], "source": "x"})
        ok, why = sgc.validate_decision(art)
        self.assertFalse(ok)
        self.assertIn("演练", why)

    def test_rehearsal_must_cover_the_chosen_criterion(self):
        art = good_artifact(evidence={"window_hours": 24.0, "samples": 288,
                                      "rehearsal_verdict": "proven",
                                      "rehearsal_detects": ["icmp"], "source": "x"})
        ok, why = sgc.validate_decision(art)
        self.assertFalse(ok)
        self.assertIn("没有证明", why)

    def test_unknown_criterion_is_refused(self):
        ok, why = sgc.validate_decision(good_artifact(criterion="magic"))
        self.assertFalse(ok)

    def test_conjunction_must_cover_three_paths(self):
        art = good_artifact(criteria=["icmp", "tcp443"])
        ok, why = sgc.validate_decision(art)
        self.assertFalse(ok)
        self.assertIn("三条路", why)


class CriterionState(unittest.TestCase):
    """③ 连续 confirm 个样本 ⇒ 才算不可达; ④ 单次抖动不算; ⑤ 判不了就说判不了。"""

    def test_two_consecutive_failures_are_unreachable(self):
        out = sgc.evaluate_criterion_state(
            [sample("fail", "fail", "fail", "2026-12-11T13:30:00+0800"),
             sample("fail", "fail", "fail", "2026-12-11T13:35:00+0800")],
            ["icmp", "tcp443", "tcp80"], confirm=2)
        self.assertEqual(out["state"], "unreachable")

    def test_single_blip_is_not_unreachable(self):
        out = sgc.evaluate_criterion_state(
            [sample("fail", "fail", "fail", "2026-12-11T13:30:00+0800"),
             sample("ok", "ok", "ok", "2026-12-11T13:35:00+0800")],
            ["icmp", "tcp443", "tcp80"], confirm=2)
        self.assertEqual(out["state"], "reachable")

    def test_unavailable_is_undeterminable_not_reachable(self):
        out = sgc.evaluate_criterion_state(
            [sample("unavailable", "fail", "fail", "2026-12-11T13:30:00+0800"),
             sample("unavailable", "fail", "fail", "2026-12-11T13:35:00+0800")],
            ["icmp", "tcp443", "tcp80"], confirm=2)
        self.assertEqual(out["state"], "undeterminable")

    def test_not_enough_samples_is_undeterminable(self):
        out = sgc.evaluate_criterion_state([sample()], ["icmp", "tcp443", "tcp80"], confirm=2)
        self.assertEqual(out["state"], "undeterminable")


@unittest.skipIf(drift_check is None, "drift_check 导入失败(工具目录不在 sys.path)")
class AlarmSurface(unittest.TestCase):
    """① 凭据不存在 ⇒ 零噪声; ② 证据不足 ⇒ warn; ③ 有效且不可达 ⇒ crit。"""

    def test_undecided_is_silent_but_visible(self):
        findings, report = drift_check.station_gateway_findings(None, None, [], None)
        self.assertEqual(findings, [], "未裁定时不该有 finding ⇒ ⇒ 每天多一条噪声")
        self.assertEqual(report["state"], "undecided")
        self.assertIn("未纳入", report["alert_surface_note"],
                      "报告里必须写明「未纳入告警面」⇒ ⇒ 不让人误以为站网关正常")
        self.assertIs(report["in_alert_surface"], False)

    def test_unproven_credential_warns(self):
        art = good_artifact(evidence={"window_hours": 1.0, "samples": 288,
                                      "rehearsal_verdict": "proven",
                                      "rehearsal_detects": ["icmp", "tcp443", "tcp80"],
                                      "source": "x"})
        findings, report = drift_check.station_gateway_findings(art, None, [], None)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warn")
        self.assertIn("未纳入", findings[0]["msg"])
        self.assertEqual(report["state"], "unproven")

    def test_valid_credential_and_unreachable_raises_crit(self):
        findings, report = drift_check.station_gateway_findings(
            good_artifact(), None,
            [sample("fail", "fail", "fail", "2026-12-11T13:30:00+0800"),
             sample("fail", "fail", "fail", "2026-12-11T13:35:00+0800")], None, confirm=2)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "crit")
        self.assertIn("站网关不可达", findings[0]["msg"])
        self.assertEqual(report["state"], "unreachable")

    def test_valid_credential_and_reachable_is_silent(self):
        findings, report = drift_check.station_gateway_findings(
            good_artifact(), None, [sample(), sample()], None, confirm=2)
        self.assertEqual(findings, [])
        self.assertEqual(report["state"], "reachable")

    def test_samples_unreadable_warns_not_reachable(self):
        findings, report = drift_check.station_gateway_findings(
            good_artifact(), None, None, "OSError: boom")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warn")
        self.assertEqual(report["state"], "undeterminable")

    def test_unreadable_credential_warns(self):
        findings, report = drift_check.station_gateway_findings(None, "ValueError: bad json",
                                                                [], None)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "warn")
        self.assertEqual(report["state"], "credential-unreadable")


@unittest.skipIf(drift_check is None, "drift_check 导入失败(工具目录不在 sys.path)")
class DiskPath(unittest.TestCase):
    """**磁盘读取路径**也要钉住 ⇒ ⇒ 免得「纯函数对了、接线错了」这类漏网。

    ⚠ 走 `FLEET_OPS_STATE` 覆盖状态目录 ⇒ ⇒ 全在临时目录里跑 ⇒ ⇒ 不碰真实机器状态。
    ⚠ §0.52 起, 磁盘路径上**有两条**独立的话: ① 判据那条(凭据/站网关状态)
      ② 观测器那条(数据源还活着吗)⇒ ⇒ 断言要**分开**看, 别混成一条。
    """

    def _run(self, tmp: Path, files: dict[str, str]) -> tuple[list[dict], dict]:
        state = tmp / "state"
        state.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (state / name).write_text(content, encoding="utf-8")
        old = os.environ.get("FLEET_OPS_STATE")
        os.environ["FLEET_OPS_STATE"] = str(state)
        # ⚠ now 钉死 ⇒ ⇒ 观测器新鲜度不依赖墙钟 ⇒ ⇒ 用例 hermetic(§0.52)
        try:
            return drift_check.station_gateway_from_disk(confirm=2, now=NOW)
        finally:
            if old is None:
                os.environ.pop("FLEET_OPS_STATE", None)
            else:
                os.environ["FLEET_OPS_STATE"] = old

    @staticmethod
    def _keys(findings):
        return sorted(f["key"] for f in findings)

    def test_no_credential_is_silent(self):
        """⚠ 凭据不存在 ⇒ ⇒ **判据那条**零噪声(§0.50 的契约)⇒ ⇒ 但观测器那条会说话。"""
        with tempfile.TemporaryDirectory() as tmp:
            findings, report = self._run(Path(tmp), {})
            criterion_side = [f for f in findings if f["key"] in ("credential", "gateway")]
            self.assertEqual(criterion_side, [], "未裁定时判据那条不该有 finding ⇒ ⇒ 每天多一条噪声")
            self.assertEqual(report["state"], "undecided")
            self.assertEqual(self._keys(findings), ["observer"])

    def test_broken_credential_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            findings, report = self._run(Path(tmp),
                                         {"station-gateway-criterion.json": "{not json"})
            self.assertIn("credential", self._keys(findings))
            cred = [f for f in findings if f["key"] == "credential"][0]
            self.assertEqual(cred["severity"], "warn")
            self.assertEqual(report["state"], "credential-unreadable")

    def test_valid_credential_and_failing_samples_raises_crit(self):
        rows = [json.dumps(sample("fail", "fail", "fail", "2026-12-11T13:30:00+0800")),
                json.dumps(sample("fail", "fail", "fail", "2026-12-11T13:35:00+0800"))]
        with tempfile.TemporaryDirectory() as tmp:
            findings, report = self._run(Path(tmp), {
                "station-gateway-criterion.json": json.dumps(good_artifact(), ensure_ascii=False),
                "station-gateway.jsonl": "\n".join(rows) + "\n",
            })
            self.assertEqual(self._keys(findings), ["gateway"])
            self.assertEqual(findings[0]["severity"], "crit")
            self.assertEqual(report["state"], "unreachable")

    def test_missing_samples_file_warns_not_reachable(self):
        """⚠ 凭据在、样本文件不在 ⇒ ⇒ 判不了 ⇒ ⇒ warn ⇒ ⇒ **绝不**报「可达」。

        ⚠ 且此时第三层**已在告警面**⇒ ⇒ 观测器那条升级成 crit(告警面瞎了)。
        """
        with tempfile.TemporaryDirectory() as tmp:
            findings, report = self._run(Path(tmp), {
                "station-gateway-criterion.json": json.dumps(good_artifact(), ensure_ascii=False),
            })
            self.assertEqual(report["state"], "undeterminable")
            self.assertIn("gateway", self._keys(findings))
            self.assertIn("observer", self._keys(findings))
            obs = [f for f in findings if f["key"] == "observer"][0]
            self.assertEqual(obs["severity"], "crit",
                             "已在告警面上时数据源死了 ⇒ ⇒ 告警面瞎了 ⇒ ⇒ 该是 crit")

    def test_corrupt_sample_lines_are_skipped_not_fatal(self):
        rows = [json.dumps(sample("fail", "fail", "fail", "2026-12-11T13:30:00+0800")),
                "{坏行",
                json.dumps(sample("fail", "fail", "fail", "2026-12-11T13:35:00+0800"))]
        with tempfile.TemporaryDirectory() as tmp:
            findings, report = self._run(Path(tmp), {
                "station-gateway-criterion.json": json.dumps(good_artifact(), ensure_ascii=False),
                "station-gateway.jsonl": "\n".join(rows) + "\n",
            })
            self.assertEqual(self._keys(findings), ["gateway"])
            self.assertEqual(findings[0]["severity"], "crit",
                             "坏行只是被跳过, 好样本仍应参与判定 ⇒ ⇒ 不许整份作废")


@unittest.skipIf(drift_check is None, "drift_check 导入失败(工具目录不在 sys.path)")
class AlertSurfaceVisibility(unittest.TestCase):
    """「未纳入告警面」必须在**人读的输出**里看得见 ⇒ ⇒ 免得被误读成「站网关正常」。

    ⚠ 这是 §0.50 复核时补的一处: 报告(JSON)里有写明, 但人看的控制台输出没写
      ⇒ ⇒ 「没有 finding」会被当成「一切正常」⇒ ⇒ 正是本轮反复在治的老毛病。
    """

    def test_report_marks_alert_surface_membership(self):
        _, rep_off = drift_check.station_gateway_findings(None, None, [], None)
        self.assertIs(rep_off.get("in_alert_surface"), False)
        _, rep_bad = drift_check.station_gateway_findings(
            good_artifact(evidence={"window_hours": 1.0, "samples": 288,
                                    "rehearsal_verdict": "proven",
                                    "rehearsal_detects": ["icmp", "tcp443", "tcp80"],
                                    "source": "x"}), None, [], None)
        self.assertIs(rep_bad.get("in_alert_surface"), False)
        _, rep_on = drift_check.station_gateway_findings(
            good_artifact(), None, [sample(), sample()], None, confirm=2)
        self.assertIs(rep_on.get("in_alert_surface"), True)

    def test_human_output_says_not_in_alert_surface(self):
        lines = drift_check.render_lines({
            "findings": [],
            "station_gateway": {"state": "undecided", "in_alert_surface": False,
                                "alert_surface_note": "「站网关不可达」**未纳入**告警面",
                                "why": "判据尚未裁定(有意为之, §0.31/§0.49)"},
        })
        joined = "\n".join(lines)
        self.assertIn("未纳入", joined)
        self.assertIn("不等于", joined, "必须写明这不等于「站网关正常」⇒ ⇒ 免得被误读")
        self.assertEqual(joined.count("未纳入"), 1,
                         "「未纳入告警面」只该说一遍 ⇒ ⇒ 重复就是没想清楚就往模板里塞")

    def test_human_output_reason_is_kept(self):
        """理由不能被模板吃掉 ⇒ ⇒ 让人知道**为什么**没纳入告警面。"""
        lines = drift_check.render_lines({
            "findings": [],
            "station_gateway": {"state": "undecided", "in_alert_surface": False,
                                "alert_surface_note": "「站网关不可达」**未纳入**告警面",
                                "why": "判据尚未裁定(有意为之, §0.31/§0.49)"},
        })
        self.assertIn("判据尚未裁定", "\n".join(lines))

    def test_human_output_silent_when_in_alert_surface(self):
        """凭据有效且判出「可达」⇒ ⇒ 没有 finding, 也不该再喊「未纳入」⇒ ⇒ 零噪声。"""
        lines = drift_check.render_lines({
            "findings": [],
            "station_gateway": {"state": "reachable", "in_alert_surface": True,
                                "why": "最近 2 个样本未全部不可达"},
        })
        self.assertEqual(lines, ["清单与现实一致"])

    def test_non_hub_has_no_station_line(self):
        lines = drift_check.render_lines({"findings": [], "station_gateway": {}})
        self.assertEqual(lines, ["清单与现实一致"])


class DecideCli(unittest.TestCase):
    """--decide: 只在「结论=candidate 且证据齐全」时写出凭据; 否则拒绝(告警保持关闭)。"""

    def _state_file(self, tmp: Path, fail: bool = False) -> Path:
        base = datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        rows = []
        for i in range(289):
            vals = ("fail", "fail", "fail") if (fail and i >= 287) else ("ok", "ok", "ok")
            rows.append({"ts": (base + timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%S%z"),
                         "gateway": "192.168.77.1", "icmp": vals[0], "tcp443": vals[1],
                         "tcp80": vals[2], "alert": False})
        p = tmp / "station-gateway.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return p

    def test_decide_writes_credential_when_candidate(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            state = self._state_file(tmp, fail=True)
            out_path = tmp / "station-gateway-criterion.json"
            proc = subprocess.run(
                [sys.executable, "-B", str(REPO / "tools" / "station_gateway_criterion.py"),
                 "--state", str(state), "--min-hours", "24",
                 "--rehearsal", str(self._rehearsal(tmp)), "--decide", str(out_path)],
                capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=120)  # §0.53: 断 stdin + 兜底超时
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            art = json.loads(out_path.read_text(encoding="utf-8"))
            ok, why = sgc.validate_decision(art)
            self.assertTrue(ok, why)
            self.assertEqual(art["criterion"], "conjunction")

    def test_decide_refuses_without_rehearsal(self):
        """⚠ 全绿窗口 + **没有**演练 ⇒ ⇒ 漏报侧没证据 ⇒ ⇒ 拒绝写凭据 ⇒ ⇒ 告警保持关闭。

        (有已证演练时全绿窗口**是**可判定的 —— 那正是 §0.49 的意义。)
        """
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            state = self._state_file(tmp, fail=False)  # 全 ok ⇒ ⇒ 零失败
            out_path = tmp / "station-gateway-criterion.json"
            proc = subprocess.run(
                [sys.executable, "-B", str(REPO / "tools" / "station_gateway_criterion.py"),
                 "--state", str(state), "--min-hours", "24",
                 "--decide", str(out_path)],
                capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=120)  # §0.53: 断 stdin + 兜底超时
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(out_path.exists(), "不可判定时竟写出了凭据 ⇒ ⇒ 告警会被误开")

    def test_decide_refuses_on_short_window(self):
        """窗口不足 24h ⇒ ⇒ 拒绝写凭据 ⇒ ⇒ 半截数据不许定判据。"""
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            state = self._state_file(tmp, fail=True)
            out_path = tmp / "station-gateway-criterion.json"
            proc = subprocess.run(
                [sys.executable, "-B", str(REPO / "tools" / "station_gateway_criterion.py"),
                 "--state", str(state), "--min-hours", "48",
                 "--rehearsal", str(self._rehearsal(tmp)), "--decide", str(out_path)],
                capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=120)  # §0.53: 断 stdin + 兜底超时
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(out_path.exists(), "窗口不足竟写出了凭据 ⇒ ⇒ 告警会被误开")

    def _rehearsal(self, tmp: Path) -> Path:
        p = tmp / "rehearsal.json"
        p.write_text(json.dumps({"verdict": "proven",
                                  "detects": ["icmp", "tcp443", "tcp80"],
                                  "reason": "test"}), encoding="utf-8")
        return p


if __name__ == "__main__":
    unittest.main()
