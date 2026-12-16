#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""中枢 crontab 的**声明化**: 清单(config/hub-crontab.toml)↔ 实机 crontab 的对账与安装。

  hub_crontab.py --check      只对账, 不写任何东西(退出码 1 = 有漂移)
  hub_crontab.py --install    把清单里的条目装到实机(先备份, 幂等, 只增不减)
  hub_crontab.py --json       机器可读输出

为什么需要它(实测, 台账 §0.54):
  中枢 crontab 有 **13 条**条目, 仓里原本只有 3 条有主人(config/schedule.toml)
  ⇒ ⇒ 另外 4 条(sync-fleet-inventory / sync-genesis-data / watchdog-ops-hub /
  slo_monitor)**完全没人管** ⇒ ⇒ 条目被删、被改、换盘重装时**没有任何东西会喊**
  ⇒ ⇒ 这正是 §0.37「8 个观测作业静默死亡」的形状(没产出 ⇒ 不产生告警)。
  ⇒ ⇒ 站网关观测器的条目更是只活在 crontab 里 ⇒ ⇒ 重装中枢就会丢
  ⇒ ⇒ 而它是 24h 判据窗口的唯一数据源(§0.52)。

设计口径:
  · **只增不减**: 清单外的行(PATH= 那些、环境自带的)**原样保留**⇒ ⇒ 不接管别人的行。
  · 按「命令身份」匹配(去掉前五段 cron 表达式后的整条命令)⇒ ⇒ 调度或重定向被改过时
    **拉回清单形态**, 而不是**追加第二条**(追加会造成同一条作业跑两遍!)。
  · **实机原样保留顺序**: 注释、空行、PATH= 行**逐行原位不动**⇒ ⇒ 只有真正缺失的
    条目才追加到末尾 ⇒ ⇒ diff 最小 ⇒ ⇒ 操作员写在 crontab 里的说明不会被打乱。
  · 安装前**先备份** crontab 到 ~/Library/Logs/fleet-ops/crontab.bak-<ts>⇒ ⇒ 可回滚;
    备份写不进去 ⇒ ⇒ **拒绝安装并以非 0 退出**(绝不换个地方偷存, 也不假装成功)。
  · 幂等: 实机已是清单形态 ⇒ ⇒ 一行不动 ⇒ ⇒ 连跑两次第二次零副作用。
  · 读不到 crontab ⇒ ⇒ 报「不可判定」(**退出码 2**), 绝不报「一致」(读不到 ≠ 没有)。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fleetlib import CONFIG, REPO, load_toml  # noqa: E402

MANIFEST = CONFIG / "hub-crontab.toml"
BACKUP_DIR = Path.home() / "Library" / "Logs" / "fleet-ops"

# ⚠ 解释器名字本身也是 .sh/.py 结尾 ⇒ ⇒ 抽「脚本名」时要排掉它们,
#   否则 "/bin/sh xxx.sh" 会被抽成 "sh"(那就永远匹配不上任何东西)。
INTERPRETERS = {"sh", "bash", "zsh", "dash", "python", "python3"}


def load_entries(manifest: Path = MANIFEST) -> list[dict]:
    """读清单。非法形态**直接报错**(不静默带病运行)。"""
    try:
        raw = load_toml(manifest)
    except (OSError, ValueError) as exc:
        raise ValueError(f"清单读不到: {exc.__class__.__name__}: {exc}") from exc
    entries = raw.get("entry") or []
    if not entries:
        raise ValueError("清单里没有条目")
    seen: set[str] = set()
    for e in entries:
        for field in ("name", "schedule", "command", "redirect", "note"):
            if not isinstance(e.get(field), str) or not e[field].strip():
                raise ValueError(f"条目字段缺失或为空: {field} (name={e.get('name')!r})")
        if e["name"] in seen:
            raise ValueError(f"条目 id 重复: {e['name']}")
        seen.add(e["name"])
        if len(e["schedule"].split()) != 5:
            raise ValueError(f"schedule 不是五段 cron 表达式: {e['schedule']!r} (name={e['name']})")
    return entries


def expand(text: str, repo: Path = REPO, home: Path | None = None) -> str:
    """$REPO / $HOME 展开成实机路径。"""
    home = home or Path.home()
    return text.replace("$REPO", str(repo)).replace("$HOME", str(home))


def render(entry: dict, repo: Path = REPO, home: Path | None = None) -> str:
    """渲染成**实机那一条**。对账时逐字比较 ⇒ ⇒ 任何改写都会被看见。

    ⚠ command 与 redirect **都要**展开(2026-12-10 自审时抓到: 只展开 command ⇒⇒
      redirect 里的 $HOME 原样留在行里 ⇒⇒ 逐字比对永远对不上 ⇒⇒ 对账变成永远漂移)。
    """
    body = f"{expand(entry['command'], repo, home)} {expand(entry['redirect'], repo, home)}"
    return f"{entry['schedule']} {body}".strip()


def script_names(command: str) -> list[str]:
    """从一条命令里抽出**它跑的那个脚本的文件名**。

    ⚠ 不能取第一个 .sh/.py 结尾的 token ⇒⇒ "/bin/sh xxx.sh" 的第一个是 "/bin/sh"
      ⇒⇒ 抽成 "sh" ⇒⇒ 永远匹配不上 ⇒⇒ 短路名单会空。
    ⇒ ⇒ 排掉解释器, 取剩下的。
    """
    out: list[str] = []
    for token in command.split():
        if not token.endswith((".sh", ".py")):
            continue
        base = Path(token).name
        if base in INTERPRETERS:
            continue
        out.append(base)
    return out


def body_of(line: str) -> str:
    """从一条 crontab 行里取出「命令身份」(去掉前五段 cron 表达式)。"""
    parts = line.strip().split(None, 5)
    return parts[5].strip() if len(parts) > 5 else ""


def read_crontab() -> tuple[str, str | None]:
    """读实机 crontab。返回 (内容, 错误描述)。"""
    try:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"{exc.__class__.__name__}: {exc}"
    if out.returncode != 0:
        # 「没有 crontab」也是非 0; 那不是错误, 是空 ⇒ ⇒ 但要如实区分
        stderr = (out.stderr or "").strip()
        if "no crontab" in stderr.lower():
            return "", None
        return "", stderr or f"crontab -l rc={out.returncode}"
    return out.stdout, None


def classify_lines(text: str) -> list[tuple[str, bool]]:
    """逐行分类, **保留原顺序**。返回 [(行, 是否托管), ...]。

    ⚠ 四类**不接管**的行(原样保留, 也不当作业报):
      ① 空行 / 注释行 —— 操作员自己写的说明 ⇒ ⇒ 位置必须不动。
      ② **环境变量赋值行**(形如 `PATH=/a:/b`)⇒ ⇒ 第一个 token 里带 `=`
         ⇒ ⇒ 判定必须看**子串**, 不能拿整行比等号(作业命令里也可能有 `=`),
         更不能看等号**个数**。
      ③ `@reboot` / `@daily` 等**特殊调度**⇒ ⇒ 不是五段表达式 ⇒ ⇒ 不按作业身份接管。
      ④ **不足六段**的行(残缺的作业行)⇒ ⇒ 没有命令身份可比对 ⇒ ⇒ 不碰。
    """
    out: list[tuple[str, bool]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out.append((line, False))
            continue
        first = stripped.split()[0]
        if "=" in first:
            out.append((line, False))
            continue
        if stripped.startswith("@"):
            out.append((line, False))
            continue
        if len(stripped.split(None, 5)) <= 5:
            out.append((line, False))
            continue
        out.append((line, True))
    return out


def split_lines(text: str) -> tuple[list[str], list[str]]:
    """拆成 (要保留的行, 托管条目行)。(兼容旧接口; 顺序无关的场合用它。)"""
    keep: list[str] = []
    managed: list[str] = []
    for line, is_managed in classify_lines(text):
        (managed if is_managed else keep).append(line)
    return keep, managed


def diff(entries: list[dict], crontab_text: str,
         repo: Path = REPO, home: Path | None = None) -> dict:
    """对账: 清单 ↔ 实机。**两个方向**都报。

    ① **missing** —— 清单里声明了, 实机却没有 ⇒ ⇒ 被删了/没装 ⇒ ⇒ 要装回去。
    ② **mismatched** —— 命令在, 但调度或重定向被改过 ⇒ ⇒ 拉回声明形态。
    ③ **undeclared** —— 实机在跑, 仓里**没有主人** ⇒ ⇒ 这正是本轮要治的病
       (中枢 crontab 曾有 4 条完全没人管)⇒ ⇒ 报出来 ⇒ ⇒ 请登记进 config/hub-crontab.toml。
       ⚠ 安装器**不会**动它们(只增不减)⇒ ⇒ 报告 ≠ 删除。
    ④ **duplicated** —— 同一条作业在实机出现**两次** ⇒ ⇒ 它会**跑两遍**
       ⇒ ⇒ 这正是「就地替换而不追加第二条」要防的后果 ⇒ ⇒ 必须报出来。
    """
    live_lines = [line for line, is_managed in classify_lines(crontab_text) if is_managed]
    live_by_body: dict[str, list[str]] = {}
    for line in live_lines:
        live_by_body.setdefault(body_of(line), []).append(line)
    declared_bodies = {body_of(render(e, repo, home)) for e in entries}
    missing: list[dict] = []
    mismatched: list[dict] = []
    ok: list[dict] = []
    duplicated: list[dict] = []
    for e in entries:
        want = render(e, repo, home)
        body = body_of(want)
        have_lines = live_by_body.get(body)
        if not have_lines:
            missing.append({"name": e["name"], "expected": want})
            continue
        have = have_lines[0]
        if have.strip() == want:
            ok.append({"name": e["name"]})
        else:
            mismatched.append({"name": e["name"], "expected": want, "live": have.strip()})
        if len(have_lines) > 1:
            duplicated.append({"name": e["name"], "count": len(have_lines),
                               "line": have.strip()})
    undeclared = [{"line": line.strip(), "body": body}
                  for body, lines in live_by_body.items()
                  if body not in declared_bodies for line in lines]
    return {"missing": missing, "mismatched": mismatched, "undeclared": undeclared,
            "duplicated": duplicated, "ok": ok,
            "live_count": len(live_lines), "declared_count": len(entries)}


def build(entries: list[dict], crontab_text: str,
          repo: Path = REPO, home: Path | None = None) -> tuple[str, list[dict]]:
    """按清单装出新的 crontab 文本。**只增不减** ⇒ ⇒ 清单外的行原样保留。

    ⇒ ⇒ 同一「命令身份」的行按清单**就地替换**(不追加第二条!)⇒ ⇒ 避免同一条作业跑两遍。
    ⇒ ⇒ **实机原有顺序逐行保持不变** ⇒ ⇒ 注释、空行、PATH= 行都留在原位
      ⇒ ⇒ 只有缺失的条目才追加到末尾 ⇒ ⇒ diff 最小。
    """
    by_body = {body_of(render(e, repo, home)): e for e in entries}
    changes: list[dict] = []
    out_lines: list[str] = []
    placed: set[str] = set()
    for line, is_managed in classify_lines(crontab_text):
        if not is_managed:
            out_lines.append(line)          # 非作业行 ⇒ ⇒ 原位保留
            continue
        body = body_of(line)
        entry = by_body.get(body)
        if entry is None:
            out_lines.append(line)          # 清单外的行 ⇒ ⇒ 原样保留, 不接管
            continue
        want = render(entry, repo, home)
        if body in placed:
            # ⚠ 同一条作业的第二行 ⇒ ⇒ **删掉它** ⇒ ⇒ 否则它会跑两遍!
            #   (「绝不追加第二条」的反面: 已经在跑两遍时, 必须收敛回一条。)
            changes.append({"name": entry["name"], "action": "removed-duplicate",
                            "was": line.strip()})
            continue
        if line.strip() == want:
            out_lines.append(line)
        else:
            out_lines.append(want)
            changes.append({"name": entry["name"], "action": "replaced",
                            "was": line.strip(), "line": want})
        placed.add(body)
    for e in entries:
        want = render(e, repo, home)
        body = body_of(want)
        if body in placed:
            continue
        out_lines.append(want)
        changes.append({"name": e["name"], "action": "added", "line": want})
    return "\n".join(out_lines) + "\n", changes


def write_crontab(text: str) -> tuple[int, str]:
    """把一段文本写进实机 crontab。返回 (返回码, stderr)。

    ⚠ `crontab -` 从 stdin 读 ⇒ ⇒ 这里用 input= ⇒ ⇒ **不能**再给 stdin=DEVNULL。
    ⚠ 这层单独抽出来是为了**可注入** ⇒ ⇒ 单测不许真的改本机 crontab。
    """
    proc = subprocess.run(["crontab", "-"], input=text, text=True, timeout=15)
    return proc.returncode, (proc.stderr or "").strip()


def install(entries: list[dict], crontab_text: str, repo: Path = REPO,
            home: Path | None = None, backup_dir: Path = BACKUP_DIR,
            writer=None) -> tuple[list[dict], str | None, str | None]:
    """装。**先备份** ⇒ ⇒ 再写。

    返回 (变更清单, 备份路径, 错误描述):
      · 无变更 ⇒ ⇒ ([], None, None)   —— 幂等, 连备份都不留。
      · 装成功 ⇒ ⇒ (changes, 备份路径, None)
      · 装失败 ⇒ ⇒ ([], None, 错误描述) —— **备份写不进去也算失败**
        ⇒ ⇒ 备份不是回滚保障的备份, 那就不叫备份。
    ⚠ writer 可注入 ⇒ ⇒ 单测**不会**真的改本机 crontab。
    """
    new_text, changes = build(entries, crontab_text, repo, home)
    if not changes:
        return [], None, None
    home = home or Path.home()
    backup_dir = backup_dir or (home / "Library" / "Logs" / "fleet-ops")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = backup_dir / f"crontab.bak-{stamp}"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup.write_text(crontab_text, encoding="utf-8")
    except OSError as exc:
        # ⚠ 备份写不进去 ⇒ ⇒ **拒绝安装** ⇒ ⇒ 不许偷偷换个地方存(那就不是可回滚的备份了)
        return [], None, f"备份写不进去: {exc.__class__.__name__}: {exc}"
    writer = writer or write_crontab
    try:
        rc, stderr = writer(new_text)
    except (OSError, subprocess.SubprocessError) as exc:
        return [], None, f"crontab 写入失败: {exc.__class__.__name__}: {exc}"
    if rc != 0:
        return [], None, f"crontab 写入返回非 0: rc={rc} {stderr}"
    return changes, str(backup), None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="只对账, 不写(默认行为)")
    ap.add_argument("--install", action="store_true", help="按清单安装(先备份)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--manifest", type=Path, default=MANIFEST)
    a = ap.parse_args()
    if a.check and a.install:
        print("--check 与 --install 互斥", file=sys.stderr)
        return 2

    try:
        entries = load_entries(a.manifest)
    except ValueError as exc:
        print(f"[拒绝] {exc}", file=sys.stderr)
        return 2

    text, err = read_crontab()
    if err:
        print(f"[不可判] crontab 读不到: {err}", file=sys.stderr)
        return 2

    if a.install:
        changes, backup, error = install(entries, text)
        if error:
            # ⚠ 失败必须**非 0 退出** ⇒ ⇒ 否则 CI/脚本会以为装上了(假成功)
            print(f"[拒绝] {error} ⇒ ⇒ 没装", file=sys.stderr)
            return 2
        if not changes:
            print("✅ 已是清单形态 ⇒ ⇒ 一行不动")
            return 0
        for c in changes:
            print(f"[{c['action']}] {c['name']}: {c.get('was', '')} ⇒ ⇒ {c['line']}")
        print(f"✅ 已装 {len(changes)} 条 ⇒ ⇒ 备份: {backup}")
        return 0

    d = diff(entries, text)
    drift = d["missing"] + d["mismatched"] + d["undeclared"] + d["duplicated"]
    if a.json:
        print(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        for m in d["missing"]:
            print(f"[缺失] {m['name']}: {m['expected']}")
        for m in d["mismatched"]:
            print(f"[不符] {m['name']}: 实机 {m['live']} ⇒ ⇒ 声明 {m['expected']}")
        for m in d["duplicated"]:
            print(f"[重复] {m['name']}: 实机出现 {m['count']} 次 ⇒ ⇒ 会跑两遍 ⇒ ⇒ "
                  f"{m['line']}")
        for m in d["undeclared"]:
            print(f"[无主] {m['line']} ⇒ ⇒ 仓里没有主人 ⇒ ⇒ 请登记进 config/hub-crontab.toml")
        if not drift:
            print(f"✅ 中枢 crontab 与清单一致 ({d['declared_count']} 条声明)")
        else:
            print(f"⚠ {len(drift)} 条漂移 ⇒ ⇒ 装回去: python3 -B tools/hub_crontab.py --install")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
