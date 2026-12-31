#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""结构化事件日志:每个调度任务跑完留一行 JSON,回答"它上次跑得怎么样"。

心跳回答"还活着吗",事件回答"成功还是失败、花了多久"。不做全量日志集中,只收这一行。

  events.py emit JOB STATUS [--duration S] [--rc N] [--detail TEXT]   追加一行(STATUS: ok|fail|skip)
  events.py tail [-n 20] [--failed] [--all]                           看最近事件;--all 含 hub 汇总的其他机器
  events.py pull                                                      hub:增量拉取 config/events.toml 里各机器的事件

文件:本机 <state>/jobs.jsonl;hub 汇总 <state>/jobs-all.jsonl(带 host 字段)。
每行 < 4KB,以 O_APPEND 写入,并发安全。jobs.jsonl 由 rotate_logs 的 logs.toml 条目轮转。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from fleetlib import CONFIG, load_toml, local_host_id, state_dir

STATUSES = ("ok", "fail", "skip")
MAX_LINE = 4000


def _file(name: str = "jobs.jsonl") -> Path:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def emit(job: str, status: str, *, duration: float | None = None, rc: int | None = None,
         detail: str | None = None, host: str | None = None, now: float | None = None) -> dict:
    if status not in STATUSES:
        raise ValueError(f"status 必须是 {STATUSES}")
    rec: dict = {"ts": round(time.time() if now is None else now, 3),
                 "host": host or local_host_id() or "?", "job": job, "status": status}
    if duration is not None:
        rec["duration_s"] = round(duration, 2)
    if rc is not None:
        rec["rc"] = rc
    if detail:
        rec["detail"] = detail[:500]
    line = json.dumps(rec, ensure_ascii=False)
    if len(line.encode()) > MAX_LINE:  # 超长就丢 detail,保证单行原子追加
        rec.pop("detail", None)
        line = json.dumps(rec, ensure_ascii=False)
    with open(_file(), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return rec


def read(path: Path, *, failed_only: bool = False) -> list[dict]:
    out: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue  # 被截断的行(轮转瞬间)直接跳过
            if not failed_only or rec.get("status") == "fail":
                out.append(rec)
    except OSError:
        pass
    return out


def fmt(rec: dict) -> str:
    t = time.strftime("%m-%d %H:%M:%S", time.localtime(rec.get("ts", 0)))
    mark = {"ok": "✓", "fail": "✗", "skip": "-"}.get(rec.get("status"), "?")
    extra = " ".join(f"{k}={rec[k]}" for k in ("duration_s", "rc") if k in rec)
    detail = f"  {rec['detail']}" if rec.get("detail") else ""
    return f"{t} {mark} {rec.get('host', '?'):<11} {rec.get('job', '?'):<22} {extra}{detail}"


def failing_jobs(records: list[dict], *, since: float) -> dict[tuple[str, str], dict]:
    """每个 (host, job) 的最近一条事件若是 fail,且发生在 since 之后,则视为"仍在失败"。"""
    last: dict[tuple[str, str], dict] = {}
    for r in records:
        last[(r.get("host", "?"), r.get("job", "?"))] = r
    return {k: r for k, r in last.items() if r.get("status") == "fail" and r.get("ts", 0) >= since}


def pull(pull_hosts: list[str], ssh_alias: dict[str, str]) -> dict[str, int]:
    """hub 增量拉取:记住每台机器已读的字节偏移,只取新增部分,追加进 jobs-all.jsonl。"""
    offs_file = _file("jobs-offsets.json")
    try:
        offs = json.loads(offs_file.read_text())
    except (OSError, ValueError):
        offs = {}
    got: dict[str, int] = {}
    for hid in pull_hosts:
        alias = ssh_alias.get(hid, hid)
        prev_consumed = int(offs.get(hid, 0))
        start = prev_consumed + 1
        # 远端单次往返同时输出 FLEET_META <size> <start_byte_1based> 与尾部字节。
        # 当远端 jobs.jsonl 被 copytruncate/重建导致 size < 已消费字节数(prev_consumed) 时，把读取起点重置为 1
        # （截断后的新文件只含截断后的新行，从 1 重读不会重发历史）；注意追平时 size == prev_consumed、
        # start == size+1 是正常 EOF，严禁按 start 判小于（否则每次追平都整文件重读，实测已复现并修正）。
        cmd = (
            'f=~/.local/state/fleet-ops/jobs.jsonl; if [ -f "$f" ]; then '
            'sz=$(wc -c < "$f" | tr -d " "); '
            f'st={start}; if [ "$sz" -lt {prev_consumed} ]; then st=1; fi; '
            'printf "FLEET_META %s %s\\n" "$sz" "$st"; '
            'tail -c +"$st" "$f"; fi'
        )
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias, cmd],
                               capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            got[hid] = -1
            continue
        if r.returncode != 0:
            got[hid] = -1
            continue
        raw = r.stdout or b""
        new_base: int | None = None
        if raw.startswith(b"FLEET_META "):
            nl = raw.find(b"\n")
            if nl == -1:
                got[hid] = -1
                continue
            try:
                _tag, _sz_s, st_s = raw[:nl].decode("ascii").split()
                st_val = int(st_s)
            except (ValueError, UnicodeDecodeError):
                got[hid] = -1
                continue
            if st_val < 1:
                got[hid] = -1
                continue
            new_base = st_val - 1
            data = raw[nl + 1:]
        else:
            # 兼容无 META 头的测试桩/旧输出：保持原有偏移语义
            data = raw
        # 只收完整的行;不完整的尾巴留到下次(偏移只推进到最后一个换行)
        cut = data.rfind(b"\n") + 1
        chunk, n = data[:cut], 0
        with open(_file("jobs-all.jsonl"), "ab") as fh:
            for line in chunk.splitlines():
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                rec["host"] = rec.get("host") or hid
                fh.write((json.dumps(rec, ensure_ascii=False) + "\n").encode())
                n += 1
        if new_base is not None:
            offs[hid] = new_base + cut
        else:
            offs[hid] = int(offs.get(hid, 0)) + cut
        got[hid] = n
    tmp_offs = offs_file.with_name(offs_file.name + ".tmp")
    tmp_offs.write_text(json.dumps(offs))
    tmp_offs.replace(offs_file)
    return got


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("emit")
    e.add_argument("job")
    e.add_argument("status", choices=STATUSES)
    e.add_argument("--duration", type=float)
    e.add_argument("--rc", type=int)
    e.add_argument("--detail")
    t = sub.add_parser("tail")
    t.add_argument("-n", type=int, default=20)
    t.add_argument("--failed", action="store_true")
    t.add_argument("--all", action="store_true", help="含 hub 汇总的其他机器")
    sub.add_parser("pull")
    a = ap.parse_args()

    if a.cmd == "emit":
        emit(a.job, a.status, duration=a.duration, rc=a.rc, detail=a.detail)
        return 0
    if a.cmd == "tail":
        recs = read(_file(), failed_only=a.failed)
        if a.all:  # 本机 + hub 汇总的其他机器,按时间合并
            recs = sorted(recs + read(_file("jobs-all.jsonl"), failed_only=a.failed), key=lambda r: r.get("ts", 0))
        for r in recs[-a.n:]:
            print(fmt(r))
        return 0
    cfg = load_toml(CONFIG / "events.toml")
    me = local_host_id()
    hosts = [h for h in cfg.get("pull", []) if h != me]
    from collect import pick_ssh_name  # 延迟导入:仅 pull 需要
    from fleetlib import load_inventory
    # 同一台机器在不同主机上叫法不同(mbp / mbp-ts):沿用 collect 的解析,取本机 ssh 配置里能解析的那个
    aliases = {h["id"]: pick_ssh_name(h) or h["id"] for h in load_inventory()}
    res = pull(hosts, aliases)
    print("拉取:", ", ".join(f"{h}={'失败' if n < 0 else n}" for h, n in res.items()) or "无")
    return 0


if __name__ == "__main__":
    sys.exit(main())
