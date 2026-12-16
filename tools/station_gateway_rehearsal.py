#!/usr/bin/env python3
"""站网关判据的**演练**(负对照 + 正对照)(2026-12-10, 台账 §0.49)。

为什么需要它(这是 §0.46 评估器的一个**真实缺口**):
  · §0.46 的评估器只从**24 小时真实样本**里选口径, 且要求「窗口内抓到过失败」
    ⇒ ⇒ **健康的网络天然没有失败** ⇒ ⇒ 窗口跑满 24h 也只会得到
    「不可判定: 一次都没失败过 ⇒ ⇒ 只能证明它没误报, 不能证明它不漏报」
    ⇒ ⇒ **第三层会永远卡住**。
  · 缺的那一半是「**它能不能发现故障**」(漏报侧)⇒ ⇒ 那个失败**不必等它自然发生**:
    用一个**保留的不可达地址**做**负对照**, 就能当场证明探针链路会报 fail。

⚠ 对照实验的两半:
  · **负对照**(负控制): 打 RFC 5737 的**保留不可达地址**(TEST-NET)⇒ ⇒ 三个口径
    都必须报 `fail` ⇒ ⇒ 证明「探测链路真的会报出不可达」⇒ ⇒ **不漏报侧成立**。
  · **正对照**(正控制): 打**真实网关** ⇒ ⇒ 三个口径都必须报 `ok` ⇒ ⇒ 证明
    「同一套探针、同一时刻, 对可达目标报的是 ok」⇒ ⇒ **同变量对照**, 不是两套环境。
  · 两侧都成立 ⇒ ⇒ 24h 窗口再补上「长跑零误报」⇒ ⇒ 判据才算**两头都验过**。

⚠ **绝不碰真实网关的可用性**: 负对照只打**保留地址** ⇒ ⇒ 不产生真告警、不改生产状态。
⚠ **样本隔离**: 演练的样本写到临时文件 ⇒ ⇒ **不污染**生产样本流。
⚠ **fail-closed**: 对照不成立(探针缺失 ⇒ `unavailable`、或保留地址居然可达 ⇒ `ok`)
  ⇒ ⇒ 结论一律「不可判定」⇒ ⇒ **绝不**把没验过的东西说成验过了。

用法:
  tools/station_gateway_rehearsal.py                      # 跑演练并打印结论
  tools/station_gateway_rehearsal.py --json               # 机器可读(供判据评估器消费)
  tools/station_gateway_rehearsal.py --state <json>        # 把结论写进文件
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OBSERVER = REPO / "hosts" / "unit-mac-03" / "bin" / "station-gateway-observer.sh"

# RFC 5737 保留段: 保证不可路由 ⇒ ⇒ 用它做负对照不会碰到任何真实主机。
NEGATIVE_TARGETS = ("203.0.113.1", "198.51.100.1", "192.0.2.1")
CRITERIA = ("icmp", "tcp443", "tcp80")


def run_observer(gateway: str | None, state_file: Path, home: Path) -> dict:
    """跑一次观测脚本, 返回它吐出的那一个样本。读不到 ⇒ ⇒ 抛异常。"""
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["STATION_STATE_FILE"] = str(state_file)
    if gateway:
        env["STATION_GATEWAY"] = gateway
    else:
        # 正对照**不覆盖**目标 ⇒ ⇒ 用脚本自己的默认值 ⇒ ⇒ 单一事实源。
        env.pop("STATION_GATEWAY", None)
    out = subprocess.run(["/bin/sh", str(OBSERVER)], capture_output=True, text=True, env=env)
    if out.returncode != 0:
        raise RuntimeError(f"观测脚本退出码 {out.returncode}: {out.stderr.strip()}")
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RuntimeError(f"观测脚本输出不是可解析的 JSON: {out.stdout!r}") from exc


def classify(sample: dict) -> dict:
    """把一个样本按「三个口径各报了什么」归类。"""
    return {key: sample.get(key) for key in CRITERIA}


def evaluate_negative(sample: dict) -> tuple[bool, str]:
    """负对照是否成立: 三个口径必须**都**报 fail(而不是 unavailable / ok)。"""
    got = classify(sample)
    if all(v == "fail" for v in got.values()):
        return True, f"负对照成立: 保留地址上三个口径都报 fail({got})"
    unavailable = [k for k, v in got.items() if v == "unavailable"]
    if unavailable:
        return False, (f"负对照**不成立**: {unavailable} 报 unavailable ⇒ ⇒ 探针没跑起来 "
                       f"⇒ ⇒ 这不是「发现故障」的证据 ⇒ ⇒ 不可判定")
    reachable = [k for k, v in got.items() if v == "ok"]
    if reachable:
        return False, (f"负对照**不成立**: {reachable} 对保留地址报 ok ⇒ ⇒ 该地址可达 "
                       f"⇒ ⇒ 失去对照意义 ⇒ ⇒ 换一个保留地址再试")
    return False, f"负对照不成立: 口径结论不齐({got}) ⇒ ⇒ 不可判定"


def evaluate_positive(sample: dict) -> tuple[bool, str]:
    """正对照是否成立: 真实网关上三个口径必须**都**报 ok。"""
    got = classify(sample)
    if all(v == "ok" for v in got.values()):
        return True, f"正对照成立: 真实网关上三个口径都报 ok"
    return False, f"正对照**不成立**: 真实网关上的结论是 {got} ⇒ ⇒ 同变量对照不成立 ⇒ ⇒ 不可判定"


def rehearse() -> dict:
    """跑一遍对照实验, 返回结论字典。"""
    result = {
        "verdict": "undecidable",
        "reason": "",
        "detects": [],
        "negative": {},
        "positive": {},
    }
    if not OBSERVER.exists():
        result["reason"] = f"观测脚本不在仓内({OBSERVER}) ⇒ ⇒ 不可判定"
        return result

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir(parents=True, exist_ok=True)

        # ── 负对照: 保留的不可达地址 ⇒ ⇒ 三个口径都该报 fail ──────────────────
        neg_sample = None
        neg_notes = []
        for target in NEGATIVE_TARGETS:
            state = Path(tmp) / f"neg-{target}.jsonl"
            try:
                sample = run_observer(target, state, home)
            except RuntimeError as exc:
                neg_notes.append(f"{target}: {exc}")
                continue
            ok, why = evaluate_negative(sample)
            result["negative"] = {"target": target, "criteria": classify(sample), "sample": sample}
            neg_notes.append(f"{target}: {why}")
            if ok:
                neg_sample = sample
                result["reason"] = why
                break
        if neg_sample is None:
            result["reason"] = ("负对照**没有**任何保留地址给出「三个口径都 fail」⇒ ⇒ "
                                + " / ".join(neg_notes)
                                + " ⇒ ⇒ 探针链路是否真的能报出不可达, **未被证明** ⇒ ⇒ 不可判定")
            return result

        # ── 正对照: 真实网关 ⇒ ⇒ 三个口径都该报 ok ───────────────────────────
        state = Path(tmp) / "pos.jsonl"
        try:
            pos_sample = run_observer(None, state, home)
        except RuntimeError as exc:
            result["reason"] = f"正对照跑不起来: {exc} ⇒ ⇒ 不可判定"
            return result
        result["positive"] = {"target": pos_sample.get("gateway"),
                               "criteria": classify(pos_sample), "sample": pos_sample}
        pos_ok, pos_why = evaluate_positive(pos_sample)
        if not pos_ok:
            result["reason"] = pos_why
            return result

        result["verdict"] = "proven"
        result["detects"] = list(CRITERIA)
        result["reason"] = (f"{result['reason']} ; {pos_why} ⇒ ⇒ "
                            f"同一套探针、同一时刻: 可达⇒ok / 不可达⇒fail ⇒ ⇒ "
                            f"三个口径的**漏报侧**都已验过 ⇒ ⇒ 可与 24h 窗口的"
                            f"「零误报」合并成完整判据")
        return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--state", type=Path, help="把结论写进这个文件")
    a = ap.parse_args()

    result = rehearse()
    if a.state:
        a.state.parent.mkdir(parents=True, exist_ok=True)
        a.state.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"结论: {result['verdict']}")
        print(f"  {result['reason']}")
        neg = result.get("negative") or {}
        pos = result.get("positive") or {}
        if neg:
            print(f"  负对照 {neg.get('target')}: {neg.get('criteria')}")
        if pos:
            print(f"  正对照 {pos.get('target')}: {pos.get('criteria')}")
        if result["verdict"] == "proven":
            print(f"  已证明能发现故障的口径: {', '.join(result['detects'])}")
    # fail-closed: 没能证明 ⇒ ⇒ 非零退出 ⇒ ⇒ 调用方不会误当成「验过了」
    return 0 if result["verdict"] == "proven" else 1


if __name__ == "__main__":
    sys.exit(main())
