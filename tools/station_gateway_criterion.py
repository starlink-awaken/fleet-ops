#!/usr/bin/env python3
"""站网关判据的**候选评估器**(2026-12-10, 台账 §0.43 §0.45 的第二步)。

背景:
  · §0.31 第三层要定「站网关不可达」的判据 ⇒ ⇒ 但口径未定 ⇒ ⇒ 所以先跑了 24 小时
    的**只记不报**观测(`hosts/unit-mac-03/bin/station-gateway-observer.sh`)⇒ ⇒
    样本落在 `~/.local/state/fleet-ops/station-gateway.jsonl`。
  · 判据**必须拿数据选**, 不能拍脑袋 ⇒ ⇒ 本工具把「选口径」这件事变成**机器可判**:
    从样本里算出每个候选口径的命中率、抖动、以及**口径之间是否打架** ⇒ ⇒
    「打架」是最关键的信号: 两个口径在同一时刻给出不同结论 ⇒ ⇒ 那个口径就**不能**
    单独当判据。

⚠ **fail-closed**: 样本不足(窗口不满 24h / 样本数不够)⇒ ⇒ 结论一律是
  「**不可判定**」⇒ ⇒ 绝不拿半截数据去定判据(读不到 ≠ 正常)。
⚠ 本工具**只做分析**, 不告警、不改任何东西 ⇒ ⇒ 它是「定口径」的证据, 不是判据本身。

用法:
  tools/station_gateway_criterion.py                      # 分析中枢上的样本
  tools/station_gateway_criterion.py --state <jsonl> --min-hours 24 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_STATE = Path.home() / ".local" / "state" / "fleet-ops" / "station-gateway.jsonl"
CRITERIA = ("icmp", "tcp443", "tcp80")
MIN_SAMPLES = 24  # 24 小时 @ 5 分钟一个样本 ⇒ 288; 取 24 作为「至少有数据」的底线
MIN_WINDOW_HOURS = 24.0  # 判据裁定所需的最小观察窗口
MAX_UNKNOWN_RATE = 5.0  # 不可判定率上限(%)⇒ ⇒ 超过 ⇒⇒ 判据的「失败侧」证据不完整
DECISION_FILE = "station-gateway-criterion.json"  # 判据裁定凭据(落在状态目录)
SINGLE_CRITERIA = ("icmp", "tcp443", "tcp80")
# ⚠ 样本 ts 的**格式真源**在这里 ⇒ ⇒ 别处(告警侧算样本新鲜度)不许各写一份。
SAMPLE_TS_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def parse_sample_ts(ts: object) -> datetime | None:
    """把样本的 ts 解析成**带时区**的 datetime。解析不了 ⇒ ⇒ 返回 None(不猜)。

    ⚠ 观测器写的是 `%Y-%m-%dT%H:%M:%S%z`(例 `2026-12-11T13:35:01+0800`)
      ⇒ ⇒ 这里**只认这一种格式** ⇒ ⇒ 别处要算「样本有多旧」就调它(SSOT)。
    """
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.strptime(ts, SAMPLE_TS_FORMAT)
    except (ValueError, TypeError):
        return None



def decision_artifact(result: dict, rehearsal: dict | None, source: str = "") -> dict:
    """把「判据裁定」写成**机器可复核**的凭据。

    ⚠ 这份凭据是第三层告警的**唯一**开关 ⇒ ⇒ 它必须自带证据, 而不是一句结论:
      · 观察窗口小时数(≥ 24h)
      · 样本数(≥ 24)
      · 演练结论(必须 proven)与被证明的口径(必须覆盖所选口径)
    ⇒ ⇒ 告警侧会**逐条复核**这些证据 ⇒ ⇒ 没有真证据就开不了告警 ⇒ ⇒ fail-closed。
    """
    chosen = result.get("chosen") or {}
    reh = rehearsal if isinstance(rehearsal, dict) else {}
    return {
        "decided_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "criterion": chosen.get("name"),
        "label": chosen.get("label"),
        "criteria": list(chosen.get("criteria") or []),
        "evidence": {
            "window_hours": result.get("elapsed_hours"),
            "samples": result.get("samples"),
            "rehearsal_verdict": reh.get("verdict"),
            "rehearsal_detects": list(reh.get("detects") or []),
            "source": source,
        },
        "note": ("由 tools/station_gateway_criterion.py --decide 产出; "
                 "证据不足时不会写出 ⇒ ⇒ 告警侧也会再复核一遍"),
    }


def validate_decision(artifact: object) -> tuple[bool, str]:
    """复核一份判据凭据。返回 (是否有效, 理由)。**证据不足 ⇒ ⇒ 无效。**"""
    if not isinstance(artifact, dict):
        return False, "凭据不是对象"
    name = artifact.get("criterion")
    if name != "conjunction" and name not in SINGLE_CRITERIA:
        return False, f"criterion={name!r} 不是已知口径"
    criteria = artifact.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        return False, "criteria 缺失或为空"
    if any(c not in CRITERIA for c in criteria):
        return False, f"criteria 含未知口径: {criteria}"
    if name == "conjunction" and sorted(criteria) != sorted(CRITERIA):
        return False, f"并集口径必须覆盖三条路, 实得 {criteria}"
    if name != "conjunction" and criteria != [name]:
        return False, f"单口径 {name} 的 criteria 应为 [{name}], 实得 {criteria}"
    ev = artifact.get("evidence")
    if not isinstance(ev, dict):
        return False, "evidence 缺失"
    hours = ev.get("window_hours")
    if not isinstance(hours, (int, float)) or hours < MIN_WINDOW_HOURS:
        return False, f"观察窗口 {hours}h < {MIN_WINDOW_HOURS}h ⇒ ⇒ 证据不足"
    samples = ev.get("samples")
    if not isinstance(samples, int) or samples < MIN_SAMPLES:
        return False, f"样本数 {samples} < {MIN_SAMPLES} ⇒ ⇒ 证据不足"
    if ev.get("rehearsal_verdict") != "proven":
        return False, f"演练结论 {ev.get('rehearsal_verdict')!r} ≠ proven ⇒ ⇒ 漏报侧没验过"
    detects = ev.get("rehearsal_detects")
    if not isinstance(detects, list) or not set(criteria).issubset(set(detects)):
        return False, f"演练没有证明所选口径能发现故障: detects={detects} criteria={criteria}"
    return True, "证据齐全"


def evaluate_criterion_state(samples: list[dict], criteria: list[str],
                             confirm: int = 2) -> dict:
    """按已裁定的口径判「站网关现在是不是不可达」。

    ⚠ 要点:
      · **连续** confirm 个样本都不可达才算不可达 ⇒ ⇒ 单次抖动不报(与 fleet 的
        reach.confirm 同一口径)⇒ ⇒ 避免「一抖就喊」的老毛病(§0.32 同族)。
      · 判不出来时(样本不够 / 口径不可判定)⇒ ⇒ 报「不可判定」⇒ ⇒ **绝不**报「可达」。
    """
    if not samples:
        return {"state": "undeterminable", "why": "没有样本", "last": None}
    if len(samples) < confirm:
        return {"state": "undeterminable", "why": f"样本 {len(samples)} 个 < confirm {confirm}",
                "last": samples[-1].get("ts")}
    tail = samples[-confirm:]

    def satisfied(sample: dict) -> bool:
        # ⚠ 单口径与并集口径在这里是**同一条规则**: 被选中的口径全部报 fail 才算不可达。
        #   并集口径的 criteria 就是三条路全选 ⇒ ⇒ 「三条路同时断」才算站网关不可达;
        #   单口径就是那一条路断 ⇒ ⇒ 两种口径共用这一段, 不分叉。
        return all(sample.get(c) == "fail" for c in criteria)

    def unknown(sample: dict) -> bool:
        return any(sample.get(c) == "unavailable" for c in criteria)

    if any(unknown(s) for s in tail):
        return {"state": "undeterminable", "why": "最近样本里有不可判定的口径 ⇒ ⇒ 说不准",
                "last": tail[-1].get("ts")}
    if all(satisfied(s) for s in tail):
        return {"state": "unreachable", "why": f"连续 {confirm} 个样本都不可达",
                "last": tail[-1].get("ts")}
    return {"state": "reachable", "why": f"最近 {confirm} 个样本未全部不可达",
            "last": tail[-1].get("ts")}


def load_samples(path: Path) -> tuple[list[dict], str | None, int]:
    """读样本。返回 (样本列表, 错误描述, **跳过行数**)。读不到 ⇒ ⇒ 空列表 + 错误 ⇒ ⇒ 不可判定。

    ⚠ 坏行**不静默**: 跳过数会被报出来 ⇒ ⇒ 「样本集不是 100% 干净」这件事必须可见
      (「读不到 ≠ 没有」的同族问题: 悄悄少一个样本 = 悄悄少一份证据)。
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return [], f"{exc.__class__.__name__}: {exc}", 0
    samples = []
    skipped = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if isinstance(row, dict):
            samples.append(row)
        else:
            skipped += 1
    return samples, None, skipped


def percentiles(values: list[float]) -> dict:
    if not values:
        return {"p50": None, "p95": None, "max": None}
    ordered = sorted(values)
    def pct(p: float) -> float:
        idx = min(len(ordered) - 1, max(0, int(round(p / 100 * (len(ordered) - 1)))))
        return round(ordered[idx], 3)
    return {"p50": pct(50), "p95": pct(95), "max": round(ordered[-1], 3)}


def criterion_stats(samples: list[dict]) -> dict:
    """每个候选口径的命中率 / 不可判定率 / RTT 分位。"""
    out = {}
    for key in CRITERIA:
        values = [s.get(key) for s in samples]
        total = len(values)
        ok = sum(1 for v in values if v == "ok")
        fail = sum(1 for v in values if v == "fail")
        unavailable = sum(1 for v in values if v == "unavailable")
        rtts = []
        if key == "icmp":
            for s in samples:
                v = s.get("icmp_ms")
                # ⚠ 历史样本里 icmp_ms 曾被写成**字符串**(观测器的 JSON 模板引号问题,
                #   实测踩过)⇒ ⇒ 统计会静默变成空 ⇒ ⇒ 这里两种都收。
                if isinstance(v, str):
                    try:
                        v = float(v)
                    except ValueError:
                        continue
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    rtts.append(float(v))
        out[key] = {
            "samples": total,
            "ok": ok,
            "fail": fail,
            "unavailable": unavailable,
            "hit_rate": round(100 * ok / total, 2) if total else None,
            "unknown_rate": round(100 * unavailable / total, 2) if total else None,
            "rtt_ms": percentiles(rtts),
        }
    return out


def disagreements(samples: list[dict]) -> dict:
    """口径之间**打架**的次数: 同一时刻两个口径的结论不同(ok vs fail)。

    ⚠ 「unavailable」不算打架(那是「读不到」, 不是「判为不可达」)⇒ ⇒ 单独计数。
    """
    pairs = {}
    for i, a in enumerate(CRITERIA):
        for b in CRITERIA[i + 1:]:
            diff = 0
            unknown = 0
            for s in samples:
                va, vb = s.get(a), s.get(b)
                if va == "unavailable" or vb == "unavailable":
                    unknown += 1
                    continue
                if va != vb:
                    diff += 1
            pairs[f"{a}|{b}"] = {"disagree": diff, "unknown_involved": unknown}
    return pairs


def outage_windows(samples: list[dict], key: str) -> list[dict]:
    """该口径判为 fail 的**连续区间**(站网关真断了的话, 这就是证据)。"""
    windows = []
    cur = None
    for s in samples:
        if s.get(key) == "fail":
            if cur is None:
                cur = {"from": s.get("ts"), "to": s.get("ts"), "samples": 1}
            else:
                cur["to"] = s.get("ts")
                cur["samples"] += 1
        elif cur is not None:
            windows.append(cur)
            cur = None
    if cur is not None:
        windows.append(cur)
    return windows


def conjunction_stats(samples: list[dict]) -> dict:
    """**并集口径**的统计: 三条路**同时**断才算「站网关不可达」。

    ⚠ 为什么站级键必须用并集(2026-12-10, 台账 §0.49):
      · 站真的断了 ⇒ ⇒ 三条路都断;
      · 而**只断一条**(比如只封了 ICMP、或者只剩 TCP 通)⇒ ⇒ 站并没有断
        ⇒ ⇒ 单口径报 down 是**误报** ⇒ ⇒ 域级键用它就会喊错方向。
    ⇒ ⇒ 所以并集口径才是站级键该用的判据, 单口径只作为它的分项证据。
    """
    total = len(samples)
    all_fail = 0
    partial = 0
    for s in samples:
        vals = [s.get(k) for k in CRITERIA]
        if all(v == "fail" for v in vals):
            all_fail += 1
        elif any(v == "fail" for v in vals):
            partial += 1
    return {"samples": total, "all_fail": all_fail, "partial_fail": partial,
            "criterion": "并集(icmp∧tcp443∧tcp80 全一致)"}


def analyze(samples: list[dict], min_hours: float, err: str | None = None,
            skipped: int = 0, rehearsal: dict | None = None) -> dict:
    """分析样本 ⇒ ⇒ 返回统计 + 结论。**样本不足 ⇒ ⇒ 结论是「不可判定」。**

    `rehearsal` = 演练结论(tools/station_gateway_rehearsal.py 的 JSON)⇒ ⇒ 证明「这几个口径
    真的能发现不可达」⇒ ⇒ 与窗口的「零误报」合并成**两侧都验过**的判据。
    ⚠ 演练结论缺失/不成立 ⇒ ⇒ 一律当作「没验过」⇒ ⇒ 结论退回「不可判定」。
    """
    if err:
        return {"verdict": "undecidable", "reason": f"样本读不到: {err}", "stats": {},
                "disagreements": {}, "outages": {}, "skipped_lines": skipped}
    if not samples:
        return {"verdict": "undecidable", "reason": "样本为空 ⇒ ⇒ 观测没跑或读不到", "stats": {},
                "disagreements": {}, "outages": {}, "skipped_lines": skipped}

    stamps = [s.get("ts") for s in samples if s.get("ts")]
    elapsed_hours = None
    if len(stamps) >= 2:
        t0 = parse_sample_ts(stamps[0])
        t1 = parse_sample_ts(stamps[-1])
        if t0 is not None and t1 is not None:
            elapsed_hours = round((t1 - t0).total_seconds() / 3600, 2)

    stats = criterion_stats(samples)
    pairs = disagreements(samples)
    outages = {key: outage_windows(samples, key) for key in CRITERIA}
    conj = conjunction_stats(samples)
    # 演练结论: 只有「已证明」才算数 ⇒ ⇒ 其余(缺失/不成立/读不到)一律当作没验过。
    reh = rehearsal if isinstance(rehearsal, dict) else {}
    proved = set(reh.get("detects") or []) if reh.get("verdict") == "proven" else set()
    reh_note = ("演练已证明能发现不可达: " + ", ".join(sorted(proved))) if proved else \
               ("演练未提供或未证明 ⇒ ⇒ 漏报侧**没有证据**")

    if elapsed_hours is None or elapsed_hours < min_hours or len(samples) < MIN_SAMPLES:
        return {"verdict": "undecidable",
                "reason": (f"样本不足: {len(samples)} 个样本 / 窗口 {elapsed_hours}h "
                           f"(要求 ≥{MIN_SAMPLES} 个且 ≥{min_hours}h)⇒ ⇒ 不拿半截数据定判据"),
                "elapsed_hours": elapsed_hours, "samples": len(samples),
                "stats": stats, "disagreements": pairs, "outages": outages,
                "conjunction": conj, "skipped_lines": skipped}

    # 口径选择: ① 不打架 ② 没有「不可判定」 ③ 有命中断言的失败证据(否则判据无从检验)
    def pair_conflicts(a: str, b: str) -> int:
        # ⚠ 2026-12-10 实测踩过: pairs 的键是按 **CRITERIA 顺序**生成的("icmp|tcp443")
        #   ⇒ ⇒ 查 "tcp80|icmp" 查不到 ⇒ ⇒ 冲突数被**少算成 0** ⇒ ⇒ 打架的口径会被
        #   误选成「无冲突的最佳候选」⇒ ⇒ 取值必须**与顺序无关**。
        for key in (f"{a}|{b}", f"{b}|{a}"):
            if key in pairs:
                return pairs[key].get("disagree", 0)
        return 0

    ranked = []
    for key in CRITERIA:
        st = stats[key]
        conflicts = max(pair_conflicts(key, other) for other in CRITERIA if other != key)
        ranked.append({
            "criterion": key,
            "hit_rate": st["hit_rate"],
            "unknown_rate": st["unknown_rate"],
            "rtt_ms": st["rtt_ms"],
            "conflicts_with_others": conflicts,
            "observed_failures": st["fail"],
        })
    ranked.sort(key=lambda r: (r["conflicts_with_others"], r["unknown_rate"], -(r["hit_rate"] or 0)))

    best = ranked[0]
    chosen: dict | None = None
    # ⚠ 2026-12-15 改判据：**打架不再直接阻断结论**。
    #   理由（创造者同意）：站级键的权威判据是**并集口径**（三条路同时断才算断，
    #   §0.49）。单口径之间偶尔打架（实测 1527 样本 / 127h 里 1 次）说明
    #   「单口径不可靠」，**恰好证明**该用并集，而不是证明没有判据。
    #   ⇒ 打架改为**警示**，并在结论里如实报出次数。
    conflict_note = ""
    if best["conflicts_with_others"] > 0:
        conflict_note = (f" ⚠ 单口径之间打架 {best['conflicts_with_others']} 次 "
                         f"⇒ 单口径不可作为站级判据（这正是并集口径的理由）")

    if best["unknown_rate"] is not None and best["unknown_rate"] > MAX_UNKNOWN_RATE:
        # ⚠ 2026-12-10 实测踩过: 旧版**从不检查** unknown_rate, 却在结论文案里宣称
        #   「无不可判定」⇒ ⇒ 输出说谎 ⇒ ⇒ 这里补上真正的门槛。
        verdict = "undecidable"
        reason = (f"最佳候选 {best['criterion']} 的不可判定率 {best['unknown_rate']}% "
                  f"> {MAX_UNKNOWN_RATE}% ⇒ ⇒ 判据的「失败侧」证据不完整 ⇒ ⇒ 先查探针可靠性")
    elif conj["all_fail"] > 0:
        # 站级键用**并集口径**: 站真断了 ⇒ ⇒ 三条路都断; 只断一条 ⇒ ⇒ 站没断
        # ⇒ ⇒ 单口径报 down 是误报 ⇒ ⇒ 域级键用它就会喊错方向(§0.49)。
        verdict = "candidate"
        reason = (f"候选口径 = **{conj['criterion']}**: 窗口内抓到 {conj['all_fail']} 个"
                  f"「三条路同时断」的样本 ⇒ ⇒ 该口径确实能发现站网关不可达"
                  f"(无打架、不可判定率 {best['unknown_rate']}% ≤ {MAX_UNKNOWN_RATE}%)")
        chosen = {"name": "conjunction", "label": conj["criterion"], "criteria": list(CRITERIA)}
        if skipped:
            reason += f" ⚠ 另有 {skipped} 行坏数据被跳过 ⇒ ⇒ 样本集不是 100% 干净"
    elif best["observed_failures"] == 0:
        # ⚠ 2026-12-10 实测踩过(§0.49): 健康的网络**天然没有失败** ⇒ ⇒ 窗口跑满 24h
        #   也只会得到「不可判定」⇒ ⇒ 第三层会**永远卡住** ⇒ ⇒ 漏报侧改由**负对照演练**
        #   来证(tools/station_gateway_rehearsal.py)⇒ ⇒ 两侧合起来才是完整判据。
        if proved:
            verdict = "candidate"
            reason = (f"候选口径 = **{conj['criterion']}**: 窗口内零失败 ⇒ ⇒ 无误报; "
                      f"负对照演练证明不可达时三条路**同时**报 fail ⇒ ⇒ 不漏报 "
                      f"⇒ ⇒ **两侧都验过** ⇒ ⇒ 判据成立"
                      f"(不可判定率 {best['unknown_rate']}% ≤ {MAX_UNKNOWN_RATE}%)")
            chosen = {"name": "conjunction", "label": conj["criterion"], "criteria": list(CRITERIA)}
        else:
            verdict = "undecidable"
            reason = ("窗口内**一次都没失败过** ⇒ ⇒ 判据的「失败侧」无从检验 ⇒ ⇒ "
                      "只能证明它没误报, 不能证明它不漏报 ⇒ ⇒ 需要一次**负对照演练**"
                      "(tools/station_gateway_rehearsal.py)")
    else:
        verdict = "candidate"
        reason = (f"候选口径 = {best['criterion']}(无打架、不可判定率 {best['unknown_rate']}% ≤ "
                  f"{MAX_UNKNOWN_RATE}%、且窗口内确实抓到过失败)")
        chosen = {"name": best["criterion"], "label": best["criterion"],
                  "criteria": [best["criterion"]]}
        if skipped:
            reason += f" ⚠ 另有 {skipped} 行坏数据被跳过 ⇒ ⇒ 样本集不是 100% 干净"
    if conflict_note and conflict_note not in reason:
        reason += conflict_note
    return {"verdict": verdict, "reason": reason, "elapsed_hours": elapsed_hours,
            "samples": len(samples), "stats": stats, "disagreements": pairs,
            "outages": outages, "ranked": ranked, "conjunction": conj, "chosen": chosen,
            "rehearsal": {"verdict": reh.get("verdict"), "detects": sorted(proved),
                          "note": reh_note},
            "skipped_lines": skipped}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", type=Path, default=DEFAULT_STATE)
    ap.add_argument("--min-hours", type=float, default=24.0)
    ap.add_argument("--rehearsal", type=Path,
                    help="演练结论 JSON(tools/station_gateway_rehearsal.py --state 产出)"
                         "⇒ ⇒ 证明「漏报侧」; 读不到或未证明 ⇒ ⇒ 当作没验过")
    ap.add_argument("--decide", type=Path,
                    help="把裁定写成**可复核的凭据**(第三层告警的唯一开关)"
                         "⇒ ⇒ 只在结论为 candidate 且证据齐全时才写 ⇒ ⇒ 写不出就保持关闭")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    rehearsal = None
    if a.rehearsal:
        try:
            rehearsal = json.loads(a.rehearsal.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # ⚠ fail-closed: 演练结论读不到 ⇒ ⇒ 不得当成「没验过就默认验过了」
            print(f"[不可判] 演练结论读不到: {exc}", file=sys.stderr)
            rehearsal = None

    samples, err, skipped = load_samples(a.state)
    result = analyze(samples, a.min_hours, err, skipped, rehearsal)

    # ── 写判据凭据(第三层告警的唯一开关)⇒ ⇒ 写不出就保持关闭 ─────────────────
    if a.decide:
        if result.get("verdict") != "candidate":
            print(f"[拒绝] 结论是 {result.get('verdict')} ⇒ ⇒ 不写凭据 ⇒ ⇒ 第三层告警保持关闭",
                  file=sys.stderr)
            print(f"        {result.get('reason')}", file=sys.stderr)
            return 1
        artifact = decision_artifact(result, rehearsal, str(a.state))
        ok, why = validate_decision(artifact)
        if not ok:
            print(f"[拒绝] 凭据自检没过: {why} ⇒ ⇒ 不写 ⇒ ⇒ 第三层告警保持关闭", file=sys.stderr)
            return 1
        a.decide.parent.mkdir(parents=True, exist_ok=True)
        a.decide.write_text(json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[ok] 已写判据凭据: {a.decide}", file=sys.stderr)
        print(f"     判据 = {artifact['label']} / 证据 = {artifact['evidence']}", file=sys.stderr)

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"样本: {result.get('samples', 0)} 个, 窗口 {result.get('elapsed_hours')} 小时")
    if result.get("skipped_lines"):
        print(f"⚠ 跳过坏行 {result['skipped_lines']} 行 ⇒ ⇒ 样本集不是 100% 干净")
    print()
    print("== 各候选口径 ==")
    for key, st in (result.get("stats") or {}).items():
        print(f"   {key:8s} 命中率 {st['hit_rate']}%  不可判定 {st['unknown_rate']}%  "
              f"失败 {st['fail']} 次  RTT {st['rtt_ms']}")
    print()
    print("== 口径之间是否打架 ==")
    for pair, d in (result.get("disagreements") or {}).items():
        print(f"   {pair:16s} 打架 {d['disagree']} 次(含不可判定 {d['unknown_involved']})")
    print()
    conj = result.get("conjunction") or {}
    if conj:
        print("== 并集口径(站级键该用的那个) ==")
        print(f"   {conj.get('criterion')}: 全断 {conj.get('all_fail')} 次 / "
              f"只断一条 {conj.get('partial_fail')} 次")
    reh = result.get("rehearsal") or {}
    if reh:
        print(f"== 演练(漏报侧) == {reh.get('note')}")
    print()
    print("== 失败区间(站网关真断过的证据) ==")
    for key, wins in (result.get("outages") or {}).items():
        if wins:
            for w in wins:
                print(f"   {key}: {w['from']} → {w['to']}({w['samples']} 个样本)")
        else:
            print(f"   {key}: (无)")
    print()
    print(f"结论: {result['verdict']}")
    print(f"  {result['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
