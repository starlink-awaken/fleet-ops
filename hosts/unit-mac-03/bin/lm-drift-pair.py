#!/usr/bin/env python3
"""lm-drift-pair.py —— 自然漂移的「成对证据」采集器(中枢 unit-mac-03)。

为什么需要它(2026-12-09):
  §0.23 的遗留项要求「等下一次自然漂移时, 看 `lms-resident.log` 与 fleet-ops 守护的
  `event=shape_drift` 是否**成对出现**」⇒ ⇒ 成对 = 纠正链路闭环。

  ⚠⚠⚥ 但**自然漂移没有固定时刻**(gemma 的默认形状 JIT 加载一天可能来几次, 也可能几天不来)
  ⇒ ⇒ 人盯着是不现实的 ⇒ ⇒ 本脚本**无人值守地持续采集**:
    ① 盯 fleet-ops 守护的 `event=shape_drift`(观测面);
    ② 盯 local-ops `lms-resident` 的 `event=shape_drift` + 纠正动作(纠正面);
    ③ 两者**按 identifier + 时间窗配对** ⇒ ⇒ 成对了就把**两份原文 + 时间差**落进证据文件。

  ⚠ 两个日志**时基不同**(守护用 UTC, lms-resident 用本地时间)⇒ ⇒ 本脚本**按内容里的
    时间戳各自解析**, 不拿文件 mtime 当准 ⇒ ⇒ 成对判定不受时基差影响。

  ⚠⚠⚥ **两种成对**(2026-12-09 补, 这是「证据攒不出来」的真堵点):
    (a) **跨源对** —— 守护的 `event=shape_drift` 与纠正方的 `event=shape_drift` 对上了
        ⇒ ⇒ 两仓各自观测到同一次漂移(最强证据);
    (b) **纠正方单侧对** —— 只有纠正方观测到漂移, 但**同一轮内**它既写了漂移事实
        又写了纠正动作 ⇒ ⇒ 那一对本身完整(观测 + 纠正)。
    ⚠ 为什么必须有 (b): 守护每 300 s 一轮、纠正方每 120 s 一轮 ⇒ ⇒ **纠正先落地**
      ⇒ ⇒ 漂移一出现就被纠正方收走 ⇒ ⇒ 守护那一轮只看到 shape_ok
      ⇒ ⇒ 【守护侧根本没有漂移行】⇒ ⇒ 只认 (a) 的话**证据永远配不出来**。
    ⚠ 单侧对**必须有纠正动作** ⇒ ⇒ 只看到漂移、没有动作(比如被 DEFERRED)不算成对。

  ⚠⚠ **本脚本只读不写生产状态**: 它只读两个日志 + 写自己的证据文件 ⇒ ⇒
    **绝不在生产制造漂移**(制造它会让网关在窗口里落到错模型 = §0.19 的事故模式)。
    ⚠⚠ 2026-12-09 复核: 中枢本机 `~/.config/omlxc/config.toml` 的
    `macmini-m4pro-24g-lm_studio` backend **真的在消费这三个常驻模型**
    ⇒ ⇒ 生产真漂移会打到 omlxc 的探活/调用路径 ⇒ ⇒ 更不能制造。

用法:
  lm-drift-pair.py --once            # 扫一遍当前日志, 落新证据(适合 cron/手动)
  lm-drift-pair.py --once --verbose  # 同上, 且把配对细节打到 stdout
  lm-drift-pair.py --status          # 只报当前统计, 不落证据

证据文件(默认):
  ~/.local/share/fleet-ops/lm-drift-pair-evidence.log
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOME = Path.home()

# ⚠⚠ 路径必须在**调用时**读环境变量, 不能在 import 时绑成常量
#   ⇒ ⇒ 否则测试(与任何想改路径的调用方)改了环境变量也不生效 ⇒ ⇒ 读到的永远是默认路径。
def guard_log_path() -> Path:
    return Path(os.environ.get("GUARD_LOG") or HOME / ".local/share/fleet-ops/lmstudio-resident-guard.log")


def resident_log_path() -> Path:
    return Path(os.environ.get("RESIDENT_LOG") or HOME / ".local/log/lms-resident.log")


def evidence_path() -> Path:
    return Path(os.environ.get("EVIDENCE_LOG") or HOME / ".local/share/fleet-ops/lm-drift-pair-evidence.log")


def state_path() -> Path:
    return Path(os.environ.get("EVIDENCE_STATE") or HOME / ".local/state/fleet-ops/lm-drift-pair.state")

# ⚠ 配对窗口: 守护每 300 s 一轮、纠正方每 120 s 一轮 ⇒ ⇒ 两侧看到同一次漂移
#   的时间差最坏也就几分钟 ⇒ ⇒ 窗口给 30 分钟足够宽松(宁可多配, 不漏配)。
PAIR_WINDOW = timedelta(minutes=30)

# ⚠ 守护日志: `2026-12-09T03:24:25Z level=WARN ... event=shape_drift identifier=... key=... index=2 drift=ctx parallel ttl expected_ctx=... observed_ctx=...`
GUARD_DRIFT_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+.*event=shape_drift\s+(?P<rest>.*)$"
)
# ⚠ local-ops 纠正方(2026-12-09 起新增): `event=shape_drift identifier=... key=... drift=... observed_ctx=...`
RESIDENT_DRIFT_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+event=shape_drift\s+(?P<rest>.*)$"
)
# ⚠ 纠正动作: `✔ 纠正 <key>: ...` / `↻ <key>: 直接 load 失败 ...` / `DEFERRED <key>: ...`
#   ⚠ 注意 `✔`/`↻` 后面**可能带一个动作词**(如「纠正」)⇒ ⇒ key 允许前面有 0-4 个中文字。
RESIDENT_ACTION_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(?P<action>[✔↻✗]|DEFERRED)\s*"
    r"(?:纠正\s*)?(?P<key>[\w.\-]+)\s*[:：]\s*(?P<rest>.*)$"
)


def _field(rest: str, name: str) -> str:
    m = re.search(rf"(?:^|\s){re.escape(name)}=([^\s]+)", rest)
    return m.group(1) if m else ""


def _parse_guard_ts(text: str) -> datetime:
    """守护日志的 UTC 时间戳 ⇒ aware datetime。"""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _parse_local_ts(text: str) -> datetime:
    """local-ops 日志的本地时间戳 ⇒ aware datetime。

    ⚠⚠⚥ **本地时区偏移必须显式确定, 不能靠运行机的时区**。
      原因: 纠正方的日志写的是**它自己那台机的本地时间**(中枢 = CST = UTC+8),
      而本采集器**可能在另一台机/另一个时区上跑**(CI 就是 UTC)⇒ ⇒ 若按运行机
      时区解释, 配对会**整整差 8 小时** ⇒ ⇒ 表现为「永远配不成对」。
      ⇒ ⇒ 偏移来源优先级:
        ① 环境变量 `LOCAL_TZ_OFFSET`(秒, 正数表示本地比 UTC 快)—— 显式指定;
        ② 否则用本机时区(采集器与日志同机时的正常路径)。
      ⇒ ⇒ 真机上两者一致(中枢 = CST); CI 上用例显式传 ① ⇒ ⇒ 行为与机器无关。
    """
    naive = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    return naive.replace(tzinfo=_local_tz())


def _local_tz() -> timezone:
    """本地时区(带偏移)。见 `_parse_local_ts` 的说明。"""
    raw = os.environ.get("LOCAL_TZ_OFFSET")
    if raw:
        try:
            seconds = int(raw)
        except ValueError:
            seconds = 0
        return timezone(timedelta(seconds=seconds))
    # ⚠ 本机时区(采集器与日志同机时的正常路径)。
    local = datetime.now().astimezone().tzinfo
    offset = local.utcoffset(None) if local is not None else timedelta(0)
    return timezone(offset or timedelta(0))


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def collect() -> dict:
    """扫两个日志 ⇒ ⇒ 抽出 {观测面漂移, 纠正面漂移, 纠正动作} 三组事件。"""
    guard_drifts = []
    for line in _read_lines(guard_log_path()):
        m = GUARD_DRIFT_RE.match(line)
        if not m:
            continue
        rest = m.group("rest")
        guard_drifts.append({
            "ts": _parse_guard_ts(m.group("ts")),
            "identifier": _field(rest, "identifier"),
            "key": _field(rest, "key"),
            "drift": _field(rest, "drift"),
            "raw": line,
        })

    resident_drifts = []
    actions = []
    for line in _read_lines(resident_log_path()):
        m = RESIDENT_DRIFT_RE.match(line)
        if m:
            rest = m.group("rest")
            resident_drifts.append({
                "ts": _parse_local_ts(m.group("ts")),
                "identifier": _field(rest, "identifier"),
                "key": _field(rest, "key"),
                "drift": _field(rest, "drift"),
                "raw": line,
            })
            continue
        m = RESIDENT_ACTION_RE.match(line)
        if m:
            actions.append({
                "ts": _parse_local_ts(m.group("ts")),
                "key": m.group("key"),
                "action": m.group("action"),
                "rest": m.group("rest"),
                "raw": line,
            })
    return {"guard": guard_drifts, "resident": resident_drifts, "actions": actions}


def pair(events: dict) -> list[dict]:
    """把观测面的漂移与纠正面的漂移/动作配成对。

    ⚠ 配对键: **identifier 优先**(两边都记了业务 identifier)⇒ ⇒ key 只作兜底
      (identifier 缺失时用 key 对)。
    ⚠ 判定: 同一 identifier(或 key) + 两侧时间差在窗口内 ⇒ ⇒ 成对。

    ⚠⚠⚥ 2026-12-09 补: **纠正方单侧成对** —— 这是「成对证据攒不出来」的**真堵点**。
      背景: fleet-ops 守护每 300 s 一轮、local-ops 纠正方每 120 s 一轮
      ⇒ ⇒ **纠正先于观测落地** ⇒ ⇒ 漂移一出现就被纠正方收走
      ⇒ ⇒ 守护那一轮只看到 shape_ok ⇒ ⇒ **守护侧根本没有漂移行**
      ⇒ ⇒ 旧的「以守护侧漂移为锚」的配对**结构上配不出对**
      ⇒ ⇒ 采集器永远写不出证据文件(实测 `--status` 恒为 成对 0/0, 哪怕真漂了)。
      ⇒ ⇒ 纠正方自己的日志里**同一轮内**就有「漂移事实 + 纠正动作」两行
      (先写 `event=shape_drift`, 再写 `✔ 纠正`)⇒ ⇒ 那本身就是一对完整的
      「观测 + 纠正」⇒ ⇒ 所以允许**单侧成对**。
      ⚠ 守护侧也看到了 ⇒ ⇒ 升级为**跨源对**(更强的证据: 两仓各自观测到同一次漂移)。
      ⚠ 单侧对**必须有纠正动作** ⇒ ⇒ 只有漂移事实没有动作(比如被 DEFERRED)
      ⇒ ⇒ 不成对、不落证据(否则「看到了漂移」会被当成「纠正链路闭环」)。
    """
    pairs = []
    used_resident = set()
    for g in events["guard"]:
        g_id, g_key = g["identifier"], g["key"]
        best = None
        for idx, r in enumerate(events["resident"]):
            same = (g_id and r["identifier"] == g_id) or (not g_id and g_key and r["key"] == g_key)
            if not same:
                continue
            if abs((r["ts"] - g["ts"]).total_seconds()) > PAIR_WINDOW.total_seconds():
                continue
            best = r
            used_resident.add(idx)
            break
        action = None
        for a in events["actions"]:
            same = (g_key and a["key"] == g_key) or (not g_key and g_id and a["key"] == g_id)
            if not same:
                continue
            if abs((a["ts"] - g["ts"]).total_seconds()) > PAIR_WINDOW.total_seconds():
                continue
            action = a
            break
        pairs.append({
            "guard": g,
            "resident_drift": best,
            "action": action,
            "paired": best is not None,
            "kind": "cross" if best is not None else "guard-only",
        })

    # ⚠⚠ 纠正方单侧成对: 纠正方自己观测到漂移 + 同窗口内确有纠正动作 ⇒ ⇒ 那一对本身完整。
    for idx, r in enumerate(events["resident"]):
        if idx in used_resident:
            continue        # 已被跨源对覆盖 ⇒ ⇒ 不再单独成对(避免同一事件入档两次)
        r_id, r_key = r["identifier"], r["key"]
        action = None
        for a in events["actions"]:
            same = (r_key and a["key"] == r_key) or (not r_key and r_id and a["key"] == r_id)
            if not same:
                continue
            if abs((a["ts"] - r["ts"]).total_seconds()) > PAIR_WINDOW.total_seconds():
                continue
            action = a
            break
        if action is None:
            continue        # ⚠ 只有漂移事实、没有纠正动作 ⇒ ⇒ 不成对(不落证据)
        pairs.append({
            "guard": None,
            "resident_drift": r,
            "action": action,
            "paired": True,
            "kind": "resident-only",
        })
    return pairs


def _fingerprint(p: dict) -> str:
    """成对证据的去重指纹。

    ⚠ 跨源对用「守护原文 + 纠正面原文」⇒ ⇒ 守护连续两轮看到同一次漂移时
      是**两条不同**的记录(两仓各自观测到)⇒ ⇒ 不会被误去重。
    ⚠ 单侧对只有纠正面原文 ⇒ ⇒ 用它当指纹。
    """
    g = p.get("guard")
    r = p.get("resident_drift")
    if g and r:
        return g["raw"] + "\n" + r["raw"]
    if r:
        return r["raw"]
    return g["raw"] if g else ""


def _gap(p: dict) -> str:
    """时间差: 观测侧 ↔ 纠正动作(有观测侧用它, 否则用纠正面漂移行)。"""
    g = p.get("guard")
    r = p.get("resident_drift")
    a = p.get("action")
    if g and r:
        return "%.0fs" % (r["ts"] - g["ts"]).total_seconds()
    if g and a:
        return "%.0fs" % (a["ts"] - g["ts"]).total_seconds()
    if r and a:
        return "%.0fs" % (a["ts"] - r["ts"]).total_seconds()
    return "N/A"


def _load_state() -> set:
    try:
        return set(json_loads_list(state_path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def json_loads_list(text: str) -> list:
    import json
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _save_state(done: set) -> None:
    import json
    try:
        target = state_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(sorted(done)), encoding="utf-8")
    except OSError:
        pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="采集自然漂移的成对证据(只读)")
    ap.add_argument("--once", action="store_true", help="扫一遍并落新证据")
    ap.add_argument("--status", action="store_true", help="只报统计, 不落证据")
    ap.add_argument("--verbose", action="store_true", help="把配对细节打到 stdout")
    args = ap.parse_args(argv)

    events = collect()
    pairs = pair(events)
    paired = [p for p in pairs if p["paired"]]

    if args.status or not args.once:
        print(f"观测面漂移(守护): {len(events['guard'])}")
        print(f"纠正面漂移(lms-resident): {len(events['resident'])}")
        print(f"纠正动作: {len(events['actions'])}")
        print(f"成对: {len(paired)} / {len(pairs)}")
        cross = sum(1 for p in paired if p.get("kind") == "cross")
        single = sum(1 for p in paired if p.get("kind") == "resident-only")
        print(f"  其中跨源对(守护也观测到) {cross} / 纠正方单侧对 {single}")
        return 0

    done = _load_state()
    fresh = []
    for p in pairs:
        fingerprint = _fingerprint(p)
        if not fingerprint:
            continue
        if fingerprint in done:
            continue
        done.add(fingerprint)
        fresh.append(p)

    if fresh:
        try:
            target = evidence_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                for p in fresh:
                    g = p["guard"]
                    fh.write("=== 成对证据 %s ===\n" % datetime.now().astimezone().isoformat(timespec="seconds"))
                    if g:
                        fh.write("[观测面/fleet-ops 守护]\n%s\n" % g["raw"])
                    else:
                        fh.write("[观测面/fleet-ops 守护]\n"
                                 "(本窗口内守护未观测到 ⇒ 纠正方 120 s 一轮已先纠正 ⇒ 跨源对配不出 ⇒ 下面这行纠正面记录自成一对)\n")
                    if p["resident_drift"]:
                        fh.write("[纠正面/local-ops lms-resident]\n%s\n" % p["resident_drift"]["raw"])
                    else:
                        fh.write("[纠正面/local-ops lms-resident]\n(本窗口内无对应漂移行)\n")
                    if p["action"]:
                        fh.write("[纠正动作]\n%s\n" % p["action"]["raw"])
                    else:
                        fh.write("[纠正动作]\n(本窗口内无纠正动作)\n")
                    if p["paired"] and p.get("kind") == "cross":
                        verdict = "成对(跨源: 守护与纠正方各自观测到同一次漂移)"
                    elif p["paired"]:
                        verdict = "成对(单源: 纠正方同轮内观测到漂移并纠正)"
                    else:
                        verdict = "未成对"
                    fh.write("结论: %s  时间差=%s\n\n" % (verdict, _gap(p)))
        except OSError as exc:
            print(f"!! 写证据文件失败: {exc}", file=sys.stderr)
            return 1
    _save_state(done)

    if args.verbose:
        for p in fresh:
            g = p["guard"]
            r = p["resident_drift"]
            print("成对=%s kind=%s identifier=%s key=%s drift=%s" % (
                p["paired"], p.get("kind", "?"),
                (g or r)["identifier"], (g or r)["key"], (g or r)["drift"]))
            if g:
                print("  观测: %s" % g["raw"])
            if r:
                print("  纠正面: %s" % r["raw"])
            if p["action"]:
                print("  动作: %s" % p["action"]["raw"])
    else:
        print(f"新成对证据: {len(fresh)} (总成对 {len(paired)}/{len(pairs)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
