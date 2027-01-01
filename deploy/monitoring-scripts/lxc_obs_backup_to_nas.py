#!/usr/bin/env python3
"""将生产观测 LXC（genesis-obs-01）已验收的本地每日备份流式异地拷贝到 NAS 并实测校验。

背景（2026-12-31 实测）：LXC 本地每日 03:30 备份正常产出（ok=true），但原温备推送脚本
sync_backup_to_standby.sh 写死旧地址 100.88.20.78 自 12-15 起每日失败，生产观测备份无异地副本；
NAS 上原有 monitoring tgz 来自 unit-mac-04 本机旧链（含每日 PARTIAL 的 omlx 配置），并非 LXC 生产备份。

安全边界：
- 只读源端（PVE pct exec 100 流式 tar），只写 NAS 专用目录 lxc-obs-monitoring（保留最近 N 份）；
- 只备份 backup.log 中该 stamp 最新记录为 ok=true 的目录，拒绝把失败/半截备份当成果；
- 流直接 ssh 管道传输不落本机大文件；NAS 端先写 .part 后原子 mv，生成并回读 sha256sum -c，
  再用 tar tzf 验证归档可读且含核心内层包，全部通过才写 status="ok" 回执。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

STAMP_RE = re.compile(r"^\d{8}-\d{6}$")
REQUIRED_INNER = (
    "alertmanager.tar.gz", "alerts-log.tar.gz", "configs.tar.gz",
    "grafana.tar.gz", "loki-data.tar.gz", "prometheus-snapshot.tar.gz",
)
TRANSFER_TIMEOUT = 600
SSH_TIMEOUT = 30


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


_PVE_SSH_CACHE: list[str] | None = None
_PVE_TARGET_USED: str | None = None


def _pve_ssh_for_target(target: str) -> list[str]:
    key = _env("LXC_BK_PVE_KEY", str(Path.home() / ".ssh/id_ed25519_um870"))
    return [_env("LXC_BK_SSH_BIN", "ssh"), "-F", "/dev/null", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8", "-o", "IdentitiesOnly=yes", "-i", key, target]


def _select_pve_ssh() -> list[str]:
    """源端 PVE 通道选择：主地址（默认 LAN）不通时回退 PVE tailnet 地址（默认 100.101.117.120）。

    两者都是同一台 PVE 宿主，命令形态均为 `pct exec 100 -- ...`，只替换 ssh 目标。
    每次进程运行只探测一次并缓存，回执通过 pve_target 记录实际选中的通道。
    """
    global _PVE_SSH_CACHE, _PVE_TARGET_USED
    if _PVE_SSH_CACHE is not None:
        return list(_PVE_SSH_CACHE)
    user = _env("LXC_BK_PVE_USER", "root")
    prim_host = _env("LXC_BK_PVE_HOST", "192.168.77.33")
    fallbacks = [h.strip() for h in _env("LXC_BK_PVE_FALLBACK_HOSTS", "100.101.117.120").split(",") if h.strip()]
    hosts = [prim_host] + [h for h in fallbacks if h != prim_host]
    for h in hosts:
        target = f"{user}@{h}"
        cand = _pve_ssh_for_target(target)
        try:
            r = run_cap(cand + ["true"], timeout=15)
        except Exception:
            continue
        if r.returncode == 0:
            _PVE_SSH_CACHE = cand
            _PVE_TARGET_USED = target
            return list(cand)
    _PVE_SSH_CACHE = _pve_ssh_for_target(f"{user}@{prim_host}")
    _PVE_TARGET_USED = f"{user}@{prim_host}"
    return list(_PVE_SSH_CACHE)


def pve_ssh_args() -> list[str]:
    return _select_pve_ssh()


def nas_ssh_args() -> list[str]:
    target = _env("LXC_BK_NAS_TARGET", "xiamingxing@100.78.228.91")
    return [_env("LXC_BK_SSH_BIN", "ssh"), "-F", "/dev/null", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8", target]


def run_cap(cmd: list[str], timeout: int = SSH_TIMEOUT) -> subprocess.CompletedProcess:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.communicate()
        raise


def latest_source_stamp(pve_dir: str) -> str | None:
    r = run_cap(pve_ssh_args() + [f"pct exec {_env('LXC_BK_CTID', '100')} -- ls -1 {pve_dir}"])
    if r.returncode != 0:
        raise RuntimeError(f"无法列出源备份目录 rc={r.returncode}")
    stamps = sorted({l.strip() for l in r.stdout.decode().splitlines() if STAMP_RE.match(l.strip())}, reverse=True)
    return stamps[0] if stamps else None


def source_stamp_ok(pve_dir: str, stamp: str) -> bool:
    r = run_cap(pve_ssh_args() + [f"pct exec {_env('LXC_BK_CTID', '100')} -- tail -n 20 {pve_dir}/backup.log"])
    if r.returncode != 0:
        return False
    last_rec = None
    for line in r.stdout.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("stamp") == stamp:
            last_rec = rec
    return bool(last_rec and last_rec.get("ok") is True)


def remote_dir() -> str:
    return _env("LXC_BK_NAS_DIR", "/home/xiamingxing/backups/lxc-obs-monitoring")


def nas_archive_verified(rdir: str, stamp: str) -> bool:
    # 外层 sha256 + 每个内层 .tar.gz 流式解出做 tar tzf 完整性校验（成员缺失时 tar -O 直接非零退出）。
    inner = (
        f"test -f {shlex.quote(stamp + '.tgz.sha256')} && "
        f"sha256sum -c {shlex.quote(stamp + '.tgz.sha256')} >/dev/null 2>&1 && ("
        + " && ".join(
            f"tar -xzOf {shlex.quote(stamp + '.tgz')} {shlex.quote('./' + m)} | tar tzf - >/dev/null"
            for m in REQUIRED_INNER
        )
        + ")"
    )
    remote = f"cd {shlex.quote(rdir)} && /bin/bash -o pipefail -c {shlex.quote(inner)}"
    check = run_cap(nas_ssh_args() + [remote], timeout=300)
    return check.returncode == 0


def stream_backup(pve_dir: str, stamp: str, rdir: str) -> int:
    pve_cmd = pve_ssh_args() + [
        f"pct exec {_env('LXC_BK_CTID', '100')} -- tar -czf - -C {pve_dir}/{stamp} ."
    ]
    part = f"{rdir}/.{stamp}.tgz.part"
    nas_cmd = nas_ssh_args() + [f"cat > '{part}'"]

    prod = subprocess.Popen(pve_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        cons = subprocess.Popen(nas_cmd, stdin=prod.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except Exception:
        try:
            os.killpg(prod.pid, signal.SIGKILL)
        except OSError:
            pass
        prod.wait()
        raise
    prod.stdout.close()
    deadline = time.time() + TRANSFER_TIMEOUT
    try:
        cons.communicate(timeout=max(5, deadline - time.time()))
    except subprocess.TimeoutExpired:
        for p in (cons, prod):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        cons.communicate()
        prod.wait()
        raise RuntimeError("传输超时已整组终止")
    prod_rc = prod.wait(timeout=15)
    if cons.returncode != 0 or prod_rc != 0:
        raise RuntimeError(f"流式传输失败 pve_rc={prod_rc} nas_rc={cons.returncode}")

    fin = run_cap(nas_ssh_args() + [
        f"cd '{rdir}' && mv -f '.{stamp}.tgz.part' '{stamp}.tgz' "
        f"&& sha256sum '{stamp}.tgz' > '{stamp}.tgz.sha256' "
        f"&& sha256sum -c '{stamp}.tgz.sha256' >/dev/null"
    ], timeout=120)
    if fin.returncode != 0:
        raise RuntimeError("NAS 端落盘或 sha256 自校验失败")


def prune_remote(rdir: str, keep: int) -> None:
    r = run_cap(nas_ssh_args() + [f"ls -1 {rdir}"], timeout=SSH_TIMEOUT)
    if r.returncode != 0:
        return
    stamps = sorted({m.group(1) for l in r.stdout.decode().splitlines()
                     if (m := re.fullmatch(r"(\d{8}-\d{6})\.tgz", l.strip()))}, reverse=True)
    for old in stamps[keep:]:
        run_cap(nas_ssh_args() + [f"rm -f '{rdir}/{old}.tgz' '{rdir}/{old}.tgz.sha256'"], timeout=SSH_TIMEOUT)


def append_receipt(rec: dict) -> Path:
    state = Path(_env("LXC_BK_STATE_DIR", str(Path.home() / ".local/state/fleet-ops")))
    state.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "pve_target": _PVE_TARGET_USED, **rec}
    with (state / "lxc-obs-nas-backup.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return state / "lxc-obs-nas-backup.jsonl"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只核对源端可备份的 stamp，不传输不清理")
    args = ap.parse_args()
    pve_dir = _env("LXC_BK_SRC_DIR", "/opt/genesis/monitoring/backups")
    rdir = remote_dir()
    keep = int(_env("LXC_BK_KEEP", "7"))
    try:
        stamp = latest_source_stamp(pve_dir)
        if not stamp:
            raise RuntimeError("源目录无日期戳备份目录")
        if not source_stamp_ok(pve_dir, stamp):
            raise RuntimeError(f"最新源备份 {stamp} 的 backup.log 非 ok=true，拒绝异地归档")
        if args.dry_run:
            # 干跑绝不写生产回执文件：防止 dry-run-ok 覆盖最近真实备份结果造成守护假绿
            print(json.dumps({"status": "dry-run-ok", "stamp": stamp, "dry_run": True}))
            return 0

        run_cap(nas_ssh_args() + [f"mkdir -p '{rdir}'"])
        if nas_archive_verified(rdir, stamp):
            prune_remote(rdir, keep)
            append_receipt({"status": "already-verified", "ok": True, "stamp": stamp, "nas_verified": True})
            print(json.dumps({"status": "already-verified", "stamp": stamp}))
            return 0

        # 传输/传后复核失败属于可自愈的瞬断场景：有界重试（默认额外 2 次），成功只写一条 ok 回执
        max_extra = max(0, int(_env("LXC_BK_RETRIES", "2")))
        backoff = max(0.0, float(_env("LXC_BK_RETRY_BACKOFF_SEC", "20")))
        max_attempts = max_extra + 1
        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                # 每次重试前清理可能残留的旧 .part，保证流写入干净起点
                run_cap(nas_ssh_args() + [f"rm -f '{rdir}/.{stamp}.tgz.part'"])
                stream_backup(pve_dir, stamp, rdir)
                if not nas_archive_verified(rdir, stamp):
                    run_cap(nas_ssh_args() + [f"rm -f '{rdir}/{stamp}.tgz' '{rdir}/{stamp}.tgz.sha256'"], timeout=SSH_TIMEOUT)
                    raise RuntimeError("传输后 sha256 / 内层归档复核未通过（已清除 NAS 坏包）")
                # 取 NAS 上 sha256 留证进回执
                hr = run_cap(nas_ssh_args() + [f"cd '{rdir}' && cut -d' ' -f1 '{stamp}.tgz.sha256'"], timeout=SSH_TIMEOUT)
                sha = hr.stdout.decode().strip() if hr.returncode == 0 else ""
                prune_remote(rdir, keep)
                extra = {"attempts": attempt} if attempt > 1 else {}
                append_receipt({"status": "ok", "ok": True, "stamp": stamp, "nas_verified": True, "sha256": sha, "keep": keep, **extra})
                print(json.dumps({"status": "ok", "stamp": stamp, "nas_verified": True, **extra}))
                return 0
            except Exception as exc:
                last_err = exc
                if attempt < max_attempts and backoff > 0:
                    time.sleep(backoff * attempt)
        raise RuntimeError(f"异地传输共尝试 {max_attempts} 次均失败，最后错误: {last_err}")
    except Exception as exc:
        append_receipt({"status": "failed", "ok": False, "error": str(exc)[:240]})
        print(f"lxc_obs_backup_to_nas FAILED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
