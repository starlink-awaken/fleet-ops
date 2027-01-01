#!/usr/bin/env python3
"""只读核对 deploy/monitoring-scripts/ 快照清单与各线上文件 SHA-256 是否一致。

用于发现「线上服务器被直接热改、未回写 git 快照」的漂移。
退出码 0：全部在管文件 SHA-256 与清单一致且所有目标主机可达；
退出码 1：存在哈希不一致（含线上缺文件）或目标主机不可达（不可达 ≠ 已验证）。
"""
from __future__ import annotations

import argparse
import base64
import datetime
import json
import shlex
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "deploy" / "monitoring-scripts" / "manifest.json"
LOCAL_HOST = "local:mbp-installed-bin"

HOST_TRANSPORTS = {
    "unit-mac-04": (
        ["ssh", "-F", "/dev/null", "-o", "ProxyCommand=none", "-o", "BatchMode=yes",
         "-o", "ConnectTimeout=8", "xiamingxing@192.168.77.204"], "/usr/bin/python3", False,
    ),
    "infra-net-01 (unit-net-01)": (
        ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes",
         "-o", "ConnectTimeout=8", "ops@100.127.82.84"], "python3", False,
    ),
    "genesis-obs-01 (LXC 100 on 285h-01)": (
        ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
         "-i", str(Path.home() / ".ssh" / "id_ed25519_um870"), "-o", "IdentitiesOnly=yes",
         "root@192.168.77.33"], "python3", True,
    ),
    "unit-node-04 (i9)": (
        ["ssh", "-F", "/dev/null", "-o", "ProxyCommand=none", "-o", "BatchMode=yes",
         "-o", "ConnectTimeout=8", "-i", str(Path.home() / ".ssh" / "id_ed25519_um870"),
         "-o", "IdentitiesOnly=yes", "root@192.168.77.215"], "python3", False,
    ),
    "exec-host-01 (proxy)": (
        ["ssh", "-F", "/dev/null", "-o", "ProxyCommand=none", "-o", "BatchMode=yes",
         "-o", "ConnectTimeout=8", "root@100.100.39.106"], "python3", False,
    ),
    "fleet-svc-b (proxy)": (
        ["ssh", "-F", "/dev/null", "-o", "ProxyCommand=none", "-o", "BatchMode=yes",
         "-o", "ConnectTimeout=8", "root@100.120.125.119"], "python3", False,
    ),
}

REMOTE_PY = (
    "import hashlib,sys\n"
    "for p in sys.argv[1:]:\n"
    "    try:\n"
    "        h=hashlib.sha256(open(p,'rb').read()).hexdigest()\n"
    "    except OSError:\n"
    "        h='MISSING'\n"
    "    print(h+' '+p)\n"
)


FALLBACK_TRANSPORTS = {
    "unit-mac-04": [
        (["ssh", "-F", "/dev/null", "-o", "ProxyCommand=ssh -o BatchMode=yes xiamingxing@100.93.88.38 nc %h %p",
          "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "xiamingxing@192.168.77.204"],
         "/usr/bin/python3", False),
    ],
    "infra-net-01 (unit-net-01)": [
        (["ssh", "-F", "/dev/null", "-o", "ProxyCommand=ssh -o BatchMode=yes xiamingxing@100.93.88.38 nc %h %p",
          "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "ops@100.127.82.84"], "python3", False),
    ],
    "genesis-obs-01 (LXC 100 on 285h-01)": [
        (["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
          "-i", str(Path.home() / ".ssh" / "id_ed25519"), "-o", "IdentitiesOnly=yes",
          "root@100.108.26.53"], "python3", False),
    ],
    "unit-node-04 (i9)": [
        (["ssh", "-F", "/dev/null", "-o", "ProxyCommand=none", "-o", "BatchMode=yes",
          "-o", "ConnectTimeout=8", "-i", str(Path.home() / ".ssh" / "id_ed25519_um870"),
          "-o", "IdentitiesOnly=yes", "root@100.99.19.109"], "python3", False),
    ],
    "exec-host-01 (proxy)": [
        (["ssh", "-F", "/dev/null", "-o", "ProxyCommand=ssh -o BatchMode=yes xiamingxing@100.93.88.38 nc %h %p",
          "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "root@192.168.77.10"], "python3", False),
    ],
    "fleet-svc-b (proxy)": [
        (["ssh", "-F", "/dev/null", "-o", "ProxyCommand=ssh -o BatchMode=yes xiamingxing@100.93.88.38 nc %h %p",
          "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "root@192.168.77.208"], "python3", False),
    ],
}


def _probe_once(transport: tuple, paths: list[str]) -> dict[str, str]:
    ssh_prefix, py_bin, via_pct = transport
    b64 = base64.b64encode(REMOTE_PY.encode()).decode()
    remote_expr = f'import base64;exec(base64.b64decode("{b64}"))'
    inner = f"{py_bin} -c {shlex.quote(remote_expr)} " + " ".join(shlex.quote(p) for p in paths)
    remote_cmd = f"pct exec 100 -- {inner}" if via_pct else inner
    cmd = list(ssh_prefix) + [remote_cmd]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=40, errors="replace")
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or f"rc={p.returncode}").strip()[:200])
    result: dict[str, str] = {}
    for line in (p.stdout or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            result[parts[1].strip()] = parts[0]
    if not result:
        raise RuntimeError("远端哈希探针返回空输出")
    return result


def local_hashes(paths: list[str]) -> dict[str, str]:
    """本机路径直接计算 SHA-256（不经 SSH；文件缺失记 MISSING）。"""
    import hashlib
    result: dict[str, str] = {}
    for p in paths:
        try:
            result[p] = hashlib.sha256(Path(p).read_bytes()).hexdigest()
        except OSError:
            result[p] = "MISSING"
    if not result:
        raise RuntimeError("本机哈希探针收到空路径列表")
    return result


def probe_host(live_host: str, paths: list[str]) -> dict[str, str]:
    """返回 {live_path: sha256}；主通道失败时依次尝试备用通道（跨地点/LAN 不可达场景）。"""
    if live_host == LOCAL_HOST:
        return local_hashes(paths)
    if live_host not in HOST_TRANSPORTS:
        raise RuntimeError(f"manifest live_host 未配置传输映射: {live_host}")
    last_err: Exception | None = None
    for transport in [HOST_TRANSPORTS[live_host]] + FALLBACK_TRANSPORTS.get(live_host, []):
        try:
            return _probe_once(transport, paths)
        except Exception as exc:
            last_err = exc
    raise RuntimeError(str(last_err or "所有传输通道均失败")[:200])


def load_manifest(manifest_path: str | None = None, git_repo: str | None = None) -> dict:
    if git_repo:
        try:
            subprocess.run(["git", "-C", git_repo, "fetch", "--quiet", "origin"],
                           capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
        r = subprocess.run(["git", "-C", git_repo, "show",
                            "origin/main:deploy/monitoring-scripts/manifest.json"],
                           capture_output=True, text=True, timeout=20, errors="replace")
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(f"git show origin/main manifest 失败: {(r.stderr or '')[:120]}")
        return json.loads(r.stdout)
    mpath = Path(manifest_path) if manifest_path else MANIFEST
    return json.loads(mpath.read_text(encoding="utf-8"))


def run_check(only_host: str | None = None, manifest_path: str | None = None,
              git_repo: str | None = None) -> dict:
    manifest = load_manifest(manifest_path, git_repo)
    by_host: dict[str, list[dict]] = defaultdict(list)
    for item in manifest.get("scripts") or []:
        if only_host and item["live_host"] != only_host:
            continue
        by_host[item["live_host"]].append(item)

    sorted_hosts = sorted(by_host.items())
    outcomes: dict[str, dict[str, str] | Exception] = {}
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(sorted_hosts)))) as pool:
        future_to_host = {
            pool.submit(probe_host, live_host, [x["live_path"] for x in items]): live_host
            for live_host, items in sorted_hosts
        }
        for fut, live_host in future_to_host.items():
            try:
                outcomes[live_host] = fut.result()
            except Exception as exc:
                outcomes[live_host] = exc

    in_sync = 0
    drifted: list[dict] = []
    unreachable: list[dict] = []
    for live_host, items in sorted_hosts:
        remote_hashes = outcomes[live_host]
        if isinstance(remote_hashes, Exception):
            unreachable.append({"live_host": live_host, "error": str(remote_hashes)[:200],
                                "files": [x["file"] for x in items]})
            continue
        for item in items:
            expected = item["sha256"]
            actual = remote_hashes.get(item["live_path"])
            if actual == expected:
                in_sync += 1
            else:
                drifted.append({
                    "file": item["file"], "live_host": live_host,
                    "live_path": item["live_path"],
                    "expected_sha256": expected, "actual_sha256": actual,
                })
    ok = not drifted and not unreachable
    return {
        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "ok": ok, "in_sync": in_sync,
        "total_selected": in_sync + len(drifted) + sum(len(u["files"]) for u in unreachable),
        "drifted": drifted, "unreachable_hosts": unreachable,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="核对监控脚本快照清单与线上 SHA-256 漂移")
    ap.add_argument("--host", help="只查指定 manifest.live_host")
    ap.add_argument("--manifest", help="指定 manifest.json 文件路径")
    ap.add_argument("--git-repo", help="指定 git 仓库路径，从 origin/main 读取 manifest.json（不受工作区新旧影响）")
    ap.add_argument("--jsonl", action="store_true", help="以单行紧凑 JSON 输出，便于追加到 .jsonl 回执文件")
    args = ap.parse_args()
    res = run_check(args.host, args.manifest, args.git_repo)
    print(json.dumps(res, ensure_ascii=False, separators=(",", ":") if args.jsonl else None,
                     indent=None if args.jsonl else 2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
